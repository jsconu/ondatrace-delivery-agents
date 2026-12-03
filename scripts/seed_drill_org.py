"""Fictional data for the real-Claude acceptance drill (docs/implementation/real-claude-acceptance-drill.md).

Adds to an EXISTING staging organization: three projects, a milestone, a dependency link, one vendor note, and project
membership for the three drill accounts. Refuses to run unless APP_ENV is "staging", so it can never seed production
or a developer's database by accident. Safe to run twice (it skips what exists). No model call.

    python scripts/seed_drill_org.py <org-id> <priya-email> <marcus-email> <dana-email>

Fictional story: Clinical Platform Integration's vendor validation is approved for May 1, 2027; Customer Deployment Rollout
(target May 10, Readiness review May 8) waits on it; a vendor note says validation will finish May 15. Dana, a project manager
without Portfolio access, is on an unrelated project only.
"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import psycopg
from psycopg.rows import dict_row

from pmo_agents.config import settings

PROJECTS = [
    ("Clinical Platform Integration", "2027-05-01"),
    ("Customer Deployment Rollout", "2027-05-10"),
    ("Unrelated Work", "2027-06-30"),
]
VENDOR_NOTE = "Vendor lead: validation will now finish May 15 instead of May 1."


def seed(conn, org_id: str, priya: str, marcus: str, dana: str) -> dict:
    org = conn.execute("SELECT id FROM orgs WHERE id = %s", (org_id,)).fetchone()
    if org is None:
        raise SystemExit("No such organization.")
    users = {}
    for label, email in (("priya", priya), ("marcus", marcus), ("dana", dana)):
        row = conn.execute(
            "SELECT u.id FROM users u JOIN user_orgs uo ON uo.user_id = u.id WHERE lower(u.email) = lower(%s) AND uo.org_id = %s",
            (email, org_id)).fetchone()
        if row is None:
            raise SystemExit(f"{email} is not a member of that organization.")
        users[label] = str(row["id"])

    ids = {}
    for name, target in PROJECTS:
        existing = conn.execute("SELECT id FROM projects WHERE org_id = %s AND project_name = %s", (org_id, name)).fetchone()
        ids[name] = str(existing["id"]) if existing else str(conn.execute(
            "INSERT INTO projects (org_id, project_name, status, target_completion_date) VALUES (%s, %s, 'finalized', %s) RETURNING id",
            (org_id, name, target)).fetchone()["id"])
    a, b, c = (ids[n] for n, _ in PROJECTS)

    if not conn.execute("SELECT 1 FROM project_milestones WHERE project_id = %s AND name = 'Readiness review'", (b,)).fetchone():
        conn.execute("INSERT INTO project_milestones (project_id, name, target_date, status) VALUES (%s, 'Readiness review', '2027-05-08', 'planned')", (b,))
    if not conn.execute("SELECT 1 FROM project_relationships WHERE org_id = %s AND source_project_id = %s AND target_project_id = %s", (org_id, a, b)).fetchone():
        conn.execute(
            "INSERT INTO project_relationships (org_id, source_project_id, target_project_id, relationship_type, description, confidence) "
            "VALUES (%s, %s, %s, 'dependency', 'Readiness waits on vendor validation.', 1.0)", (org_id, a, b))
    if not conn.execute("SELECT 1 FROM inbox_messages WHERE org_id = %s AND body = %s", (org_id, VENDOR_NOTE)).fetchone():
        conn.execute("INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, 'meeting_transcript', 'Vendor lead', %s)", (org_id, VENDOR_NOTE))

    # Dana: no Portfolio access, so she sees only her own project.
    conn.execute("UPDATE user_orgs SET can_access_portfolio = false WHERE org_id = %s AND user_id = %s", (org_id, users["dana"]))
    for project, user, role in ((a, users["priya"], "manager"), (b, users["marcus"], "manager"), (c, users["dana"], "manager")):
        conn.execute(
            "INSERT INTO project_members (project_id, user_id, role) VALUES (%s, %s, %s) ON CONFLICT (project_id, user_id) DO UPDATE SET role = EXCLUDED.role",
            (project, user, role))
    return {"projects": len(ids), "org_id": org_id}


def main(argv: list[str]) -> int:
    if settings.app_env != "staging":
        print("Refusing to seed: APP_ENV is not 'staging'. This script is for the isolated staging environment only.")
        return 2
    if len(argv) != 4:
        print(__doc__)
        return 2
    with psycopg.connect(settings.database_url, row_factory=dict_row) as conn:
        result = seed(conn, *argv)
        conn.commit()
    print(f"Seeded {result['projects']} projects, a dependency link, a milestone and a vendor note.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
