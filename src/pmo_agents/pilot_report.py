"""The weekly pilot report: how one design-partner organization's week went, in plain language.

For the operator and the partner's sponsor. It reads what Ondatrace already records -- findings and
their reviews, proposals, decisions, feedback reports, pilot ratings, page views, analysis windows,
job runs and the AI ledger -- and makes no model calls. It never includes source text, finding
headlines or anyone's name: only counts, dates and rates.

Some measures can't come from the app (time spent chasing status updates, support hours). The report
lists them as questions to ask the sponsor, so they're gathered every week the same way.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

# Findings Ondatrace shows on Today (not the generic recheck notices, which ask for a check rather than
# say something).
_SHOWN_FINDING = "finding_type <> 'source_recheck'"
_WRONG_REASONS = ("wrong", "wrong_project")

MANUAL_QUESTIONS = (
    "How many hours of support did this partner need from us this week?",
    "Which one item this week was most useful, and what did someone do because of it?",
)


def _one(conn, sql: str, params: tuple):
    row = conn.execute(sql, params).fetchone()
    return next(iter(row.values())) if row else None


def _rate(part, whole):
    return round(part / whole, 2) if whole else None


def weekly(conn, org_id: str, *, end: datetime | None = None, days: int = 7) -> dict:
    """Counts for the `days` before `end` (now by default), plus pilot-to-date firsts."""
    end = end or datetime.now(timezone.utc)
    start = end - timedelta(days=days)
    window = (org_id, start, end)
    org = conn.execute("SELECT name, created_at FROM orgs WHERE id = %s", (org_id,)).fetchone()
    if org is None:
        raise ValueError("No such organization.")

    # Time to first value, pilot to date.
    first_source = _one(conn, "SELECT min(created_at) FROM inbox_messages WHERE org_id = %s", (org_id,))
    first_useful = _one(conn, "SELECT min(at) FROM ("
                              " SELECT min(recorded_at) AS at FROM pilot_review_measurements "
                              "  WHERE org_id = %s AND assessment = 'useful'"
                              " UNION ALL SELECT min(reviewed_at) FROM attention_finding_reviews "
                              "  WHERE org_id = %s AND status = 'resolved'"
                              " UNION ALL SELECT min(reviewed_at) FROM state_change_proposals "
                              "  WHERE org_id = %s AND status = 'accepted') firsts",
                        (org_id, org_id, org_id))

    shown = _one(conn, f"SELECT count(*) FROM portfolio_findings WHERE org_id = %s AND {_SHOWN_FINDING} "
                       "AND first_observed_at >= %s AND first_observed_at < %s", window)
    proposals = _one(conn, "SELECT count(*) FROM state_change_proposals WHERE org_id = %s "
                           "AND created_at >= %s AND created_at < %s", window)
    completed = _one(conn, "SELECT count(DISTINCT finding_id) FROM attention_finding_reviews "
                           "WHERE org_id = %s AND status = 'resolved' AND reviewed_at >= %s AND reviewed_at < %s", window)
    dismissed = _one(conn, "SELECT count(DISTINCT finding_id) FROM attention_finding_reviews "
                           "WHERE org_id = %s AND status = 'dismissed' AND reviewed_at >= %s AND reviewed_at < %s", window)
    accepted = _one(conn, "SELECT count(*) FROM state_change_proposals WHERE org_id = %s AND status = 'accepted' "
                          "AND reviewed_at >= %s AND reviewed_at < %s", window)
    rejected = _one(conn, "SELECT count(*) FROM state_change_proposals WHERE org_id = %s AND status = 'rejected' "
                          "AND reviewed_at >= %s AND reviewed_at < %s", window)
    open_now = _one(conn, f"SELECT count(*) FROM portfolio_findings WHERE org_id = %s AND status = 'open' "
                          f"AND {_SHOWN_FINDING}", (org_id,))
    reports = conn.execute("SELECT reason, count(*) AS n FROM result_feedback WHERE org_id = %s "
                           "AND created_at >= %s AND created_at < %s GROUP BY reason", window).fetchall()
    by_reason = {r["reason"]: r["n"] for r in reports}
    wrong = sum(by_reason.get(r, 0) for r in _WRONG_REASONS)
    ratings = conn.execute("SELECT assessment, count(*) AS n FROM pilot_review_measurements WHERE org_id = %s "
                           "AND recorded_at >= %s AND recorded_at < %s GROUP BY assessment", window).fetchall()
    rated = {r["assessment"]: r["n"] for r in ratings}
    decisions = _one(conn, "SELECT count(*) FROM decision_records WHERE org_id = %s "
                           "AND created_at >= %s AND created_at < %s", window)
    active_people = _one(conn, "SELECT count(DISTINCT user_id) FROM page_views WHERE org_id = %s "
                               "AND viewed_at >= %s AND viewed_at < %s", window)
    members = _one(conn, "SELECT count(*) FROM user_orgs WHERE org_id = %s", (org_id,))
    analyses = _one(conn, "SELECT count(*) FROM analysis_windows WHERE org_id = %s AND closed_at IS NOT NULL "
                          "AND opened_at >= %s AND opened_at < %s", window)
    refreshes = _one(conn, "SELECT count(*) FROM analysis_windows WHERE org_id = %s AND kind = 'refresh' "
                           "AND opened_at >= %s AND opened_at < %s", window)
    failed_runs = _one(conn, "SELECT count(*) FROM job_runs WHERE org_id = %s AND status = 'failed' "
                             "AND started_at >= %s AND started_at < %s", window)
    from pmo_agents.llm_usage import usage_by_org
    usage = usage_by_org(conn, days=days, org_id=org_id)
    ai_cost = round(sum(u["cost_usd"] for u in usage), 2) if usage else 0.0

    handled = (completed or 0) + (dismissed or 0) + (accepted or 0) + (rejected or 0)
    acted = (completed or 0) + (accepted or 0)
    return {
        "organization": org["name"], "from": start, "to": end,
        "time_to_first_value": {
            "first_source_at": first_source, "first_useful_at": first_useful,
            "days": round((first_useful - first_source).total_seconds() / 86400, 1)
                    if first_source and first_useful and first_useful >= first_source else None,
        },
        "items": {"new_findings": shown, "new_proposals": proposals, "open_now": open_now,
                  "completed": completed, "accepted": accepted, "dismissed": dismissed, "rejected": rejected,
                  "acted_on_share": _rate(acted, handled)},
        "quality": {"reported_wrong": wrong, "reports_by_reason": by_reason,
                    "wrong_rate": _rate(wrong, (shown or 0) + (proposals or 0)),
                    "rated_useful": rated.get("useful", 0), "rated_not_useful": rated.get("not_useful", 0),
                    "rated_unsure": rated.get("uncertain", 0)},
        "decisions_recorded": decisions,
        "engagement": {"active_people": active_people, "members": members},
        "operations": {"analyses_completed": analyses, "refreshes": refreshes, "failed_background_runs": failed_runs,
                       "ai_cost_usd": ai_cost},
        "time": _time(conn, org_id, start, end),
        "ask_the_sponsor": list(MANUAL_QUESTIONS),
    }


def _time(conn, org_id: str, start: datetime, end: datetime) -> dict:
    """Net time saved from the in-product time check (pilot_time), by role and in total -- never by
    person -- and this week's review timings."""
    from statistics import mean, median
    from pmo_agents import pilot_time
    people = pilot_time.summary(conn, org_id)["people"]
    compared = [p for p in people if p["net_saved_per_week"] is not None]
    by_role = {}
    from pmo_agents.pilot_setup import ROLE_NAMES
    for role in ROLE_NAMES:
        nets = [p["net_saved_per_week"] for p in compared if p["role"] == role]
        by_role[role] = {"people": len(nets), "average_net_saved_per_week": round(mean(nets), 1) if nets else None}
    seconds = [r["review_seconds"] for r in conn.execute(
        "SELECT review_seconds FROM pilot_review_measurements WHERE org_id = %s AND recorded_at >= %s "
        "AND recorded_at < %s AND review_seconds IS NOT NULL", (org_id, start, end)).fetchall()]
    stopped = {}
    for p in people:
        if p["stopped_chasing"]:
            stopped[p["stopped_chasing"]] = stopped.get(p["stopped_chasing"], 0) + 1
    return {
        "baseline_answered": sum(1 for p in people if p["baseline_hours"] is not None),
        "compared": len(compared),
        "net_saved_per_week": round(sum(p["net_saved_per_week"] for p in compared), 1) if compared else None,
        "ondatrace_hours_per_week": round(sum(p["ondatrace_hours"] or 0 for p in compared), 1) if compared else None,
        "setup_hours_total": round(sum(p["setup_total"] or 0 for p in people), 1) if any(p["setup_total"] for p in people) else None,
        "by_role": by_role, "leaders_stopped_chasing": stopped,
        "median_review_seconds": median(seconds) if seconds else None,
    }


def _fmt(value, unit=""):
    return "none yet" if value is None else f"{value}{unit}"


def as_markdown(report: dict) -> str:
    """The report as a short plain-language page."""
    t, i, q, e, o = (report["time_to_first_value"], report["items"], report["quality"],
                     report["engagement"], report["operations"])
    tm = report["time"]
    share = f"{round(i['acted_on_share'] * 100)}%" if i["acted_on_share"] is not None else "none handled yet"
    wrong = f"{round(q['wrong_rate'] * 100)}%" if q["wrong_rate"] is not None else "no items yet"
    lines = [
        f"# {report['organization']}: pilot week ending {report['to']:%b %d, %Y}",
        "",
        "## Value",
        f"- Days from first source to first useful item: {_fmt(t['days'])}",
        f"- New findings: {i['new_findings']}; new proposed changes: {i['new_proposals']}; still open on Today: {i['open_now']}",
        f"- Acted on: {i['completed'] + i['accepted']} (completed {i['completed']}, accepted {i['accepted']}); "
        f"dismissed or rejected: {i['dismissed'] + i['rejected']}. Share acted on: {share}",
        f"- Decisions recorded: {report['decisions_recorded']}",
        "",
        "## Quality",
        f"- Reported as wrong: {q['reported_wrong']} ({wrong} of new items)",
        f"- Other reports: " + (", ".join(f"{k.replace('_', ' ')} {v}" for k, v in q["reports_by_reason"].items()
                                          if k not in _WRONG_REASONS) or "none"),
        f"- Ratings: useful {q['rated_useful']}, not useful {q['rated_not_useful']}, unsure {q['rated_unsure']}",
        "",
        "## Time",
        f"- Time checks: baseline from {tm['baseline_answered']} people; {tm['compared']} compared with week 4 or 8",
        f"- Net hours saved a week, counting Ondatrace's own time: {_fmt(tm['net_saved_per_week'])}"
        f" (Ondatrace itself: {_fmt(tm['ondatrace_hours_per_week'])} h; one-off setup so far: {_fmt(tm['setup_hours_total'])} h)",
        f"- Average per leader: {_fmt(tm['by_role']['leader']['average_net_saved_per_week'])} h; "
        f"per project manager: {_fmt(tm['by_role']['project_manager']['average_net_saved_per_week'])} h",
        f"- Leaders who stopped collecting status by hand: "
        + (", ".join(f"{k} {v}" for k, v in tm["leaders_stopped_chasing"].items()) or "not asked yet"),
        f"- Typical time to review an item this week: {_fmt(tm['median_review_seconds'], ' s')}",
        "",
        "## Use and running costs",
        f"- People who opened Ondatrace: {e['active_people']} of {e['members']}",
        f"- Analyses completed: {o['analyses_completed']} (refreshes on request: {o['refreshes']}); "
        f"failed background runs: {o['failed_background_runs']}",
        f"- AI cost this week: ${o['ai_cost_usd']:.2f} (estimate from recorded usage)",
        "",
        "## Ask the sponsor",
        *[f"- {question}" for question in report["ask_the_sponsor"]],
    ]
    return "\n".join(lines) + "\n"
