"""Attention as one member sees it: the only way to read the Today queue, an attention item, or
anything counted from them.

Every read is bound to a viewer, so the visibility rule can't be skipped by leaving an argument out.
An item is shown only when both halves of the rule hold:
- the viewer can read every source message it rests on (source_access.py, traced by
  evidence_chain.py) -- an item built on someone else's connected email or calendar is hidden;
- it is within the viewer's scope (project_members.resolve_today_scope) -- a project manager
  without Portfolio access sees only items touching their own projects.

The queue, one item's page, the actions on it, the menu count, the per-project counts, the MCP
server and attention alerts (members_who_can_see) all go through this module, so they can't
disagree about who sees what.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from pmo_agents import source_marks
from pmo_agents.portfolio_intelligence import calibration, detector_calibration, snoozes
from pmo_agents.portfolio_intelligence.attention import (
    Item, item_headline, iter_queue_batches, iter_open_key_batches, summarize_by_project, split_for_leader,
)
from pmo_agents.portfolio_intelligence.attention_detail import build_detail
from pmo_agents.portfolio_intelligence.evidence_chain import item_audiences, item_readers, source_links
from pmo_agents.project_members import resolve_today_scope
from pmo_agents.source_access import EVERYONE, can_see

from pmo_agents.portfolio_intelligence.item_kinds import ITEM_TYPES, item_projects as _item_projects


def _normal_text(value) -> str:
    """Stable presentation identity text: case/spacing differences do not create a second concern."""
    return " ".join(str(value or "").casefold().split())


def _concern_identity(item: dict) -> tuple:
    """Identity for exact duplicate portfolio-reasoning concerns.

    Only portfolio_insight is deduped here. Other finding kinds can legitimately have identical
    wording while representing separate source notices, detector records or decisions; collapsing
    those would hide real work. Underlying portfolio-insight rows also remain intact for auditability.
    """
    if item.get("kind") != "portfolio_insight":
        return ("item", item.get("detail_type"), str(item.get("id")))
    return (
        "portfolio_insight",
        tuple(sorted(str(p) for p in (item.get("project_ids") or []))),
        _normal_text(item.get("headline")),
        _normal_text(item.get("why")),
        _normal_text(item.get("action")),
    )

# A low-severity portfolio finding that nothing new has touched for this long folds out of Today's
# list into "Quiet for a while": still open (silence never resolves it), back as soon as a new source
# touches it. Medium and higher never fold: a quiet risk is often a real one (a contract that lapses
# unless renewed), and the 120-day replay lost most such storylines when medium findings folded too.
QUIET_AFTER = timedelta(days=3)
QUIET_SEVERITIES = {"low"}


def _quiet_keys(conn, org_id: str, items: list[dict], now: datetime) -> set:
    """Which of these items have gone quiet: see QUIET_AFTER."""
    cutoff = now - QUIET_AFTER

    def aware(value):
        return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value

    candidates = [i for i in items if i.get("kind") == "portfolio_insight" and i.get("severity") in QUIET_SEVERITIES
                  and i.get("first_observed_at") and aware(i["first_observed_at"]) <= cutoff]
    if not candidates:
        return set()
    cited = {i["id"]: [str(r["inbox_message_id"]) for r in i.get("evidence_refs") or []
                       if isinstance(r, dict) and r.get("inbox_message_id")] for i in candidates}
    ids = sorted({m for ms in cited.values() for m in ms})
    when = {str(r["id"]): aware(r["at"]) for r in conn.execute(
        "SELECT id, COALESCE(occurred_at, created_at) AS at FROM inbox_messages WHERE org_id = %s AND id = ANY(%s::uuid[])",
        (org_id, ids)).fetchall()} if ids else {}
    return {("finding", str(i["id"])) for i in candidates
            if all(when.get(m) is None or when[m] <= cutoff for m in cited[i["id"]])}


def _valid_item(item_type: str, item_id: str) -> bool:
    if item_type not in ITEM_TYPES:
        return False
    try:
        uuid.UUID(str(item_id))
    except ValueError:
        return False
    return True


def _member_scope(conn, org_id: str, user_id: str) -> set[str] | None:
    """The projects a member is limited to, None for the whole org, or an empty set for someone who
    isn't a member at all (they see nothing)."""
    row = conn.execute(
        "SELECT is_owner, can_access_portfolio FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, user_id),
    ).fetchone()
    if row is None:
        return set()
    scope = resolve_today_scope(
        conn, org_id, str(user_id),
        is_owner=bool(row["is_owner"]), can_access_portfolio=bool(row["is_owner"] or row["can_access_portfolio"]),
    )
    return set(scope["project_ids"]) if scope["restricted"] else None


_TAKEAWAY_TEXT = ("headline", "why", "detail", "description", "rationale", "action")


def _reword_quotes(item: dict, excerpts: list[str]) -> None:
    """A takeaway a leader sees mustn't repeat the source's words (pilot spec). Any wording that does
    is replaced: the headline with a plain description, the rest left out."""
    from pmo_agents.leader_sharing import plain_takeaway, repeats_source
    for key in _TAKEAWAY_TEXT:
        if isinstance(item.get(key), str) and repeats_source(item[key], excerpts):
            item[key] = plain_takeaway(item) if key == "headline" else None
    if isinstance(item.get("reasoning"), list):
        item["reasoning"] = [r for r in item["reasoning"]
                             if not repeats_source(r[0] if isinstance(r, (list, tuple)) else str(r), excerpts)]
    if isinstance(item.get("facts"), list):
        item["facts"] = [f for f in item["facts"]
                         if not (isinstance(f, dict) and repeats_source(f.get("text"), excerpts))]
    proposal = item.get("proposal")
    if isinstance(proposal, dict):
        import json
        item["proposal"] = {k: v for k, v in proposal.items()
                            if not repeats_source(v if isinstance(v, str) else json.dumps(v, default=str), excerpts)}
        item["proposal"]["evidence_refs"] = []


class AttentionView:
    """`only_projects`: the projects this member is limited to, or None for the whole org. Web
    requests pass the scope they already resolved (it includes the operator override); everything
    else uses for_member()."""

    def __init__(self, conn, org_id: str, viewer_user_id: str, *, only_projects: list[str] | set[str] | None = None,
                 as_of: datetime | None = None):
        if not viewer_user_id:
            raise ValueError("an attention view needs the id of the member who is looking")
        self._conn = conn
        self._org_id = org_id
        self._viewer = str(viewer_user_id)
        self._only = None if only_projects is None else {str(p) for p in only_projects}
        self._private: set[Item] = set()
        # Items this viewer sees as a takeaway only (leader_sharing): never with their source text.
        self._takeaway_only: set[Item] = set()
        self._excerpts: dict[Item, list[str]] = {}
        # The viewer's own items whose takeaway already reaches the organization's leaders.
        self._shared: set[Item] = set()
        self._has_leaders: bool | None = None
        self._snoozes: dict[Item, object] | None = None
        # The time quiet items are judged against (a replay passes its own clock).
        self._as_of = as_of

    @classmethod
    def for_member(cls, conn, org_id: str, user_id: str) -> AttentionView:
        """The view for a member looked up from the database (background work, the MCP server)."""
        return cls(conn, org_id, user_id, only_projects=_member_scope(conn, org_id, str(user_id)))

    @property
    def only_projects(self) -> set[str] | None:
        return self._only

    def _narrow(self, project_ids: list[str] | None) -> list[str] | None:
        if self._only is None:
            return project_ids
        if project_ids is None:
            return sorted(self._only)
        return [p for p in project_ids if str(p) in self._only]

    def narrow(self, project_ids: list[str] | None) -> list[str] | None:
        """The projects this viewer may look at among project_ids (None: all they may see; an empty
        list: none of them)."""
        return self._narrow(project_ids)

    def visibility(self, items: list[Item]) -> tuple[set[Item], set[Item]]:
        """(visible, only_you) for a batch of items: the ones this viewer may see, and among them
        the ones resting only on the viewer's own sources. No state is kept between calls."""
        readers, takeaway, excerpts = item_audiences(self._conn, self._org_id, items)
        visible = {item for item, r in readers.items() if can_see(r, self._viewer)}
        summary = {item for item, r in takeaway.items() if item not in visible and can_see(r, self._viewer)}
        if summary:
            # A takeaway whose own wording is sensitive never reaches a leader (pilot spec).
            from pmo_agents.leader_sharing import sensitive
            summary = {item for item in summary
                       if not sensitive(item_headline(self._conn, self._org_id, item[0], item[1]))}
        visible |= summary
        if self._only is not None and visible:
            projects = _item_projects(self._conn, self._org_id, sorted(visible))
            visible = {item for item in visible if projects[item] & self._only}
        self._takeaway_only.difference_update(items)
        self._takeaway_only |= summary & visible
        for item in summary & visible:
            self._excerpts[item] = excerpts.get(item, [])
        self._shared.difference_update(items)
        self._shared |= {item for item in visible if takeaway[item] != readers[item]}
        return visible, {item for item in visible if readers[item] == frozenset([self._viewer])}

    @property
    def viewer_id(self) -> str:
        return self._viewer

    def _org_has_leaders(self) -> bool:
        if self._has_leaders is None:
            from pmo_agents.leader_sharing import leaders
            self._has_leaders = bool(leaders(self._conn, self._org_id) - {self._viewer})
        return self._has_leaders

    def takeaway_only(self, item_type: str, item_id: str) -> bool:
        """Whether this viewer last saw the item as a takeaway only: its sources' text, senders and
        quotes must not be shown to them."""
        return (item_type, str(item_id)) in self._takeaway_only

    def history(self, **filters):
        """Reviewed rows under the same current permissions as live suggestions."""
        from pmo_agents.portfolio_intelligence.attention_history import read
        return read(self._conn, self._org_id, self, **filters)

    def _visible(self, items: list[Item]) -> set[Item]:
        visible, private = self.visibility(items)
        self._private.difference_update(items)
        self._private |= private
        return visible

    def _snoozed(self) -> dict[Item, object]:
        """Items this member snoozed off their own Today (snoozes.py), loaded once per view."""
        if self._snoozes is None:
            self._snoozes = snoozes.active(self._conn, self._org_id, self._viewer)
        return self._snoozes

    def snoozed_until(self, item_type: str, item_id: str):
        return self._snoozed().get((item_type, str(item_id)))

    def snoozed_items(self) -> list[dict]:
        """This member's snoozed items they can still see, soonest back first, for Today's folded list."""
        out = []
        for (item_type, item_id), until in self._snoozed().items():
            if self.can_see(item_type, item_id):
                headline = item_headline(self._conn, self._org_id, item_type, item_id)
                if headline is not None:
                    out.append({"type": item_type, "id": item_id, "headline": headline, "until": until})
        return out

    def _mark_private(self, item: dict, key: Item) -> dict:
        # only_you: it rests on the viewer's own connected email or calendar, so no other member sees it.
        item["only_you"] = key in self._private
        # takeaway_only: shared from someone else's own source; show what changed, never the quotes.
        item["takeaway_only"] = key in self._takeaway_only
        if item["takeaway_only"]:
            _reword_quotes(item, self._excerpts.get(key, []))
        # On the viewer's own items: whether leaders already see the takeaway, or the viewer may share it.
        item["shared_with_leaders"] = key in self._shared
        item["can_share"] = item["only_you"] and not item["shared_with_leaders"] and self._org_has_leaders()
        return item

    def queue(self, limit: int = 7, project_ids: list[str] | None = None, per_source: bool = False) -> list[dict]:
        """Up to `limit` items this member may see, most important first. project_ids narrows it
        further (a project manager's chosen focus, or one project's own page). Items only this
        member can see carry only_you=True. per_source: also the per-source proposals that portfolio
        reasoning keeps off Today -- for a project's own page, where they are reviewed."""
        if limit <= 0:
            return []
        scope = self._narrow(project_ids)
        from pmo_agents.portfolio_intelligence.materiality import select_top
        # Every kind competes for the exact top K. Hidden candidates never influence scores.
        return select_top(self._candidates(scope, per_source), limit, **self._ranking_options())

    def _ranking_options(self):
        from pmo_agents.project_members import user_project_ids
        return dict(
            my_projects=set(user_project_ids(self._conn, self._org_id, self._viewer)),
            adjustments=calibration.adjustments(self._conn, self._org_id, self._viewer, self._visible),
            detector_adjustments=detector_calibration.adjustments(self._conn, self._org_id, self._visible),
        )

    def shared_queue(self, limit: int = 20) -> list[dict]:
        """Organization-readable concerns only, filtered before selecting the top K.

        Publishing a review must not copy one person's Personal Sources or depend on how
        many hidden items outrank shared concerns. The review pins evidence again when saved.
        """
        from itertools import islice
        from pmo_agents.portfolio_intelligence.evidence_chain import resolve_item_evidence
        from pmo_agents.portfolio_intelligence.materiality import select_top

        def shared():
            candidates = iter(self._candidates(self._narrow(None), per_source=True))
            while batch := list(islice(candidates, 100)):
                keys = [(i["detail_type"], str(i["id"])) for i in batch]
                _, readers = resolve_item_evidence(self._conn, self._org_id, keys)
                yield from (item for item,key in zip(batch,keys) if readers[key] is EVERYONE)

        return select_top(shared(), limit, **self._ranking_options()) if limit>0 else []

    def day_sections(self, *, zone, now=None, project_ids=None, leader=False, before=None, on=None, page=1,
                     per_source=False):
        """Today's best items, with seven earlier days folded separately. per_source: also the
        per-source suggestions for these projects (a project manager's own Today).

        All visible candidates contribute to counts. Retain five cards per displayed
        earlier day, seven current cards (or the leader's existing project buckets).
        Prefer a batch's stored review day; otherwise use the first-seen date.
        Neither date changes on re-observation, so a scan never resets item age.
        """
        from pmo_agents.portfolio_intelligence.materiality import score_candidates, select_top
        now = now or datetime.now(timezone.utc)
        today = now.astimezone(zone).date()
        earlier, retained = {}, {}
        options = self._ranking_options()

        def current():
            for index, item in enumerate(score_candidates(
                self._candidates(self._narrow(project_ids), per_source), now=now, **options,
            )):
                opened = item.get("opened_at") or item.get("first_observed_at") or now
                if opened.tzinfo is None:
                    opened = opened.replace(tzinfo=timezone.utc)
                day = item.get("today_review_on") or opened.astimezone(zone).date()
                if day >= today:
                    yield item
                    continue
                if before and day >= before:
                    continue
                if on and day != on:
                    continue
                group = earlier.setdefault(day, {"day": day, "count": 0, "urgent": 0})
                group["count"] += 1
                group["urgent"] += int(item.get("severity") in {"high", "critical"})
                if day not in retained:
                    retained[day] = []
                    if len(retained) > 7:
                        del retained[min(retained)]
                if day in retained:
                    bucket = retained[day]
                    bucket.append(((item.get("severity") != "critical", -item["ranking"]["score"], index), item))
                    bucket.sort(key=lambda entry: entry[0])
                    del bucket[page * 25 if on else 5:]

        if leader:
            portfolio = split_for_leader(current())
            queue = portfolio["lead"]
        else:
            portfolio = None
            queue = select_top(current(), 7, now=now, **options)
        days = sorted(retained, reverse=True)
        groups = [{**earlier[day], "items": [i for _, i in retained[day]][(page - 1) * 25:] if on
                   else [i for _, i in retained[day]]} for day in days]
        return {"queue": queue, "portfolio": portfolio, "earlier": groups,
                "earlier_total": sum(g["count"] for g in earlier.values()),
                "earlier_urgent": sum(g["urgent"] for g in earlier.values()),
                "older_before": days[-1] if len(earlier) > len(days) else None,
                "today": today}

    def leader_queue(self, lead_limit: int = 7, per_project: int = 3):
        """Complete visible counts and exact best items per group, without a 500-candidate cutoff."""
        from pmo_agents.portfolio_intelligence.materiality import score_candidates
        return split_for_leader(score_candidates(self._candidates(self._narrow(None)), **self._ranking_options()),
                                lead_limit=lead_limit, per_project=per_project)

    def _candidates(self, scope, per_source: bool = False, quiet: bool = False):
        """Visible, deduplicated, unsnoozed items. quiet=False (Today and its counts) leaves out items
        that have gone quiet; quiet=True yields only those (Today's folded list)."""
        snoozed = self._snoozed()
        seen_concerns = set()
        now = self._as_of or datetime.now(timezone.utc)
        try:
            for batch in iter_queue_batches(self._conn, self._org_id, self._visible, scope, per_source):
                quiet_keys = _quiet_keys(self._conn, self._org_id, batch, now)
                for item in batch:
                    key = (item['detail_type'], str(item['id']))
                    item["takeaway_only"] = key in self._takeaway_only
                source_marks.attach_source_tools(self._conn, self._org_id, batch)
                for item in batch:
                    key = (item['detail_type'], str(item['id']))
                    concern = _concern_identity(item)
                    if concern in seen_concerns:
                        continue
                    # Mark the concern seen before snooze filtering: snoozing one historical duplicate
                    # must not let another row for the same concern leak back onto Today.
                    seen_concerns.add(concern)
                    if key not in snoozed and (key in quiet_keys) == quiet:
                        yield self._mark_private(item, key)
                # Presentation retains only_you on each selected item, not an unbounded ID cache.
                self._private.difference_update((i['detail_type'], str(i['id'])) for i in batch)
                self._takeaway_only.difference_update((i['detail_type'], str(i['id'])) for i in batch)
                self._shared.difference_update((i['detail_type'], str(i['id'])) for i in batch)
        finally:
            self._private.clear()
            self._takeaway_only.clear()
            self._shared.clear()

    def quiet_items(self, project_ids: list[str] | None = None) -> list[dict]:
        """Open items that have gone quiet (QUIET_AFTER), for Today's folded list, newest first."""
        items = list(self._candidates(self._narrow(project_ids), quiet=True))
        return sorted(items, key=lambda i: i.get("last_observed_at") or i.get("first_observed_at"), reverse=True)

    def count(self, project_ids: list[str] | None = None, per_source: bool = False) -> int:
        """How many distinct open concerns this member may see and hasn't snoozed.

        Count consumes the same deduped candidate stream as queue/leader/project summaries so the
        Today badge can never count hidden duplicate rows that the user will not actually see.
        """
        return sum(1 for _ in self._candidates(self._narrow(project_ids), per_source))

    def summary_by_project(self) -> dict[str, dict]:
        """project id -> {"count", "decision_needed", "severity"} over the items this member may see,
        so the Projects and Portfolio lists never count something Today hides from them."""
        return summarize_by_project(self._candidates(self._narrow(None)))

    def can_see(self, item_type: str, item_id: str) -> bool:
        """Whether this member may see (and so act on) the item. False for unknown types and bad ids;
        an item from another org or one that doesn't exist is caught by the action itself."""
        return _valid_item(item_type, item_id) and bool(self._visible([(item_type, str(item_id))]))

    def item(self, item_type: str, item_id: str) -> dict | None:
        """Everything behind one item, or None when it doesn't exist in this org, the type or id is
        invalid, or this member may not see it -- all indistinguishable to the caller."""
        if not _valid_item(item_type, item_id):
            return None
        key = (item_type, str(item_id))
        links = source_links(self._conn, self._org_id, [key])[key]
        if not self._visible([key]):
            return None
        detail = build_detail(self._conn, self._org_id, item_type, str(item_id), links, self._viewer)
        if detail:
            from pmo_agents.portfolio_intelligence.materiality import rank_items
            from pmo_agents.project_members import user_project_ids
            rank_items(
                [detail],
                my_projects=set(user_project_ids(self._conn, self._org_id, self._viewer)),
                adjustments=calibration.adjustments(self._conn, self._org_id, self._viewer, self._visible),
                detector_adjustments=detector_calibration.adjustments(self._conn, self._org_id, self._visible),
            )
        return self._mark_private(detail, key) if detail else None


def members_who_can_see(conn, org_id: str, items: list[Item]) -> tuple[list[dict], dict[Item, list[dict]]]:
    """Every member of the org, and for each item the members who may see it under the same rule as
    AttentionView. For background work that reaches several people at once (attention alerts)."""
    members = [
        dict(r) for r in conn.execute(
            "SELECT u.id::text AS id, u.email FROM users u JOIN user_orgs uo ON uo.user_id = u.id "
            "WHERE uo.org_id = %s ORDER BY u.email",
            (org_id,),
        ).fetchall()
    ]
    scopes = {m["id"]: _member_scope(conn, org_id, m["id"]) for m in members}
    readers = item_readers(conn, org_id, items)
    projects = _item_projects(conn, org_id, items)
    out = {}
    for item in items:
        out[item] = [
            m for m in members
            if can_see(readers[item], m["id"]) and (scopes[m["id"]] is None or scopes[m["id"]] & projects[item])
        ]
    return members, out

