"""The brief: what industry watch shows an organization right now, decided in one place.

Built once per request from the org's profile and its open items. The section weights (more /
normal / less) are applied here: 'less' keeps only what needs action, 'more' puts that section
first. The Industry watch page reads the stories, sections and suggestions; Today reads the items
that need action (guidance.annotate places them inside the suggestions they bear on).
"""

from __future__ import annotations

from pmo_agents.industry_watch import tools

_RANK = {"more": 0, "normal": 1, "less": 2}


class Brief:
    def __init__(self, conn, org_id: str):
        self._conn = conn
        self._org_id = org_id
        self.profile = tools.fetch_profile(conn, org_id)
        self.weights: dict = self.profile.get("kind_weights") or {}
        self.items = self._weighted(tools.open_items(conn, org_id))

    def _weighted(self, items: list[dict]) -> list[dict]:
        kept = [i for i in items if not (self.weights.get(i["kind"]) == "less" and i["urgency"] != "act")]
        return sorted(kept, key=lambda i: (i["urgency"] != "act", _RANK[self.weights.get(i["kind"], "normal")]))

    def sections(self) -> list[str]:
        return [k for k in tools.KINDS if any(i["kind"] == k for i in self.items)]

    def stories(self, section: str | None = None) -> list[dict]:
        """In reading order; the first is the lead story."""
        return [i for i in self.items if not section or i["kind"] == section]

    def needs_action(self, limit: int = 6) -> list[dict]:
        """Outside changes a project should respond to now -- what Today carries."""
        return [i for i in self.items if i["urgency"] == "act"][:limit]

    def suggestions(self) -> list[dict]:
        return tools.suggestions(self._conn, self._org_id, self.profile)
