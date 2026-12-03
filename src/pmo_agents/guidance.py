"""Guidance in the workflow: everything Ondatrace adds to a suggestion beyond the suggestion itself.

For a viewer and the Today items they can see (AttentionView), annotate() sets on each item:
- people_side: the change management, training and enablement side of its next step;
- coaching_tip: the viewer's own latest "try next time" advice in the matching category, or a
  general tip (private: built only from the viewer's own reviews);
- industry_prompts: outside changes from the industry brief that bear on the same projects, at most
  two per item, shown as context rather than instructions.

It returns the outside changes that need action but matched no item; Today shows those as
suggestions of their own. Routes call this once instead of assembling guidance themselves.
"""

from __future__ import annotations

from pmo_agents.coaching.tips import tips_for_items
from pmo_agents.industry_watch.brief import Brief
from pmo_agents.industry_watch.tools import attach_prompts, project_ids_of
from pmo_agents.portfolio_intelligence.people_side import people_side


def annotate(
    conn, org_id: str, viewer_user_id: str, items: list[dict], brief: Brief | None = None, *,
    industry: bool = True, only_projects: set[str] | list[str] | None = None,
) -> list[dict]:
    """industry: whether the viewer may see Industry watch at all (it follows the Projects access
    toggle). only_projects: the projects the viewer is limited to (AttentionView.only_projects);
    outside changes about other projects are left out for them."""
    from pmo_agents.pilot_scope import available
    for item in items:
        item["people_side"] = people_side(item)
    # Paused features add nothing to Today (pilot_scope.py).
    if available("coaching", conn, org_id):
        tips_for_items(conn, org_id, str(viewer_user_id), items)
    if not industry or not available("industry_watch", conn, org_id):
        return []
    prompts = (brief or Brief(conn, org_id)).needs_action()
    if only_projects is not None:
        allowed = {str(p) for p in only_projects}
        prompts = [p for p in prompts if project_ids_of(p) & allowed]
    return attach_prompts(prompts, items)
