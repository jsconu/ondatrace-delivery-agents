"""The pilot's time check (docs/pilot-spec.md, "What the pilot measures": net time saved).

Each person in a pilot organization answers a short set of questions three times: a baseline about a
typical week before Ondatrace, then at weeks 4 and 8 about a typical week now, including the time
Ondatrace itself takes (setup, reviewing, fixing wrong or duplicate suggestions). Net time saved is the
baseline minus the latest week, counting Ondatrace's own time against it, so the product can't look
like it saves time just by moving work somewhere else.

Every answer is optional; a blank means "rather not say", never zero. Hours are per week unless the
question says otherwise.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

CHECKPOINTS = ("baseline", "week4", "week8")
DUE_AFTER = {"week4": timedelta(days=28), "week8": timedelta(days=56)}
MAX_HOURS = 80

# The work Ondatrace is meant to take off people's hands, asked every time.
WORK = {
    "chasing": "Collecting or chasing status updates",
    "writing": "Writing status reports and updates",
    "meetings": "Status and review meetings",
    "own_ai": "Building or maintaining your own AI tools for this (prompts, custom GPTs, agents)",
}
# The time Ondatrace itself takes, asked at weeks 4 and 8.
OVERHEAD = {
    "reviewing": "Reviewing Ondatrace's suggestions",
    "fixing": "Fixing wrong or duplicate suggestions",
}
SETUP = ("setup_total", "Setting up Ondatrace so far, in total (connecting tools, the setup steps)")
STOPPED = ("stopped_chasing", "Have you stopped collecting status by hand?", ("yes", "partly", "no"))


def questions(checkpoint: str, *, leader: bool) -> list[dict]:
    """The questions for one check, in order: number fields in hours, and one choice for leaders."""
    if checkpoint not in CHECKPOINTS:
        raise ValueError(checkpoint)
    out = [{"key": k, "label": v, "kind": "hours"} for k, v in WORK.items()]
    if checkpoint != "baseline":
        out += [{"key": k, "label": v, "kind": "hours"} for k, v in OVERHEAD.items()]
        out.append({"key": SETUP[0], "label": SETUP[1], "kind": "hours", "total": True})
        if leader:
            out.append({"key": STOPPED[0], "label": STOPPED[1], "kind": "choice", "choices": STOPPED[2]})
    return out


def answered(conn, org_id: str, user_id: str) -> dict[str, dict]:
    return {r["checkpoint"]: dict(r) for r in conn.execute(
        "SELECT checkpoint, answers, created_at FROM pilot_time_checks WHERE org_id = %s AND user_id = %s",
        (org_id, user_id)).fetchall()}


def due(conn, org_id: str, user_id: str, now: datetime | None = None) -> str | None:
    """The check this person should answer now in a pilot organization, if any: the baseline straight
    away, then week 4 and week 8 counted from when they answered the baseline."""
    org = conn.execute("SELECT is_pilot FROM orgs WHERE id = %s", (org_id,)).fetchone()
    if not org or not org["is_pilot"]:
        return None
    done = answered(conn, org_id, user_id)
    if "baseline" not in done:
        return "baseline"
    now = now or datetime.now(timezone.utc)
    started = done["baseline"]["created_at"]
    for checkpoint in ("week4", "week8"):
        if checkpoint not in done and now - started >= DUE_AFTER[checkpoint]:
            return checkpoint
    return None


def parse(checkpoint: str, form: dict, *, leader: bool) -> dict:
    """Validated answers from a submitted form. Raises ValueError with a message for the person."""
    answers = {}
    for q in questions(checkpoint, leader=leader):
        raw = str(form.get(q["key"]) or "").strip()
        if not raw:
            continue
        if q["kind"] == "choice":
            if raw not in q["choices"]:
                raise ValueError(f"Choose an answer for: {q['label']}")
            answers[q["key"]] = raw
            continue
        try:
            hours = float(raw)
        except ValueError:
            raise ValueError(f"Use a number of hours for: {q['label']}") from None
        limit = 500 if q.get("total") else MAX_HOURS
        if not 0 <= hours <= limit:
            raise ValueError(f"Use between 0 and {limit} hours for: {q['label']}")
        answers[q["key"]] = round(hours, 1)
    return answers


def save(conn, org_id: str, user_id: str, checkpoint: str, answers: dict) -> None:
    conn.execute(
        "INSERT INTO pilot_time_checks (org_id, user_id, checkpoint, answers) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (org_id, user_id, checkpoint) DO UPDATE SET answers = EXCLUDED.answers, created_at = now()",
        (org_id, user_id, checkpoint, json.dumps(answers)))


def _work_hours(answers: dict) -> float | None:
    values = [answers[k] for k in WORK if k in answers]
    return round(sum(values), 1) if values else None


def summary(conn, org_id: str) -> dict:
    """Per person: baseline weekly hours, latest weekly hours with Ondatrace's own time counted, and the
    net weekly saving; plus the totals across people who answered both. Setup time is reported
    separately (it's a one-off, not weekly)."""
    rows = conn.execute(
        "SELECT t.user_id, u.email, uo.work_role, t.checkpoint, t.answers FROM pilot_time_checks t "
        "JOIN users u ON u.id = t.user_id LEFT JOIN user_orgs uo ON uo.org_id = t.org_id AND uo.user_id = t.user_id "
        "WHERE t.org_id = %s ORDER BY u.email", (org_id,)).fetchall()
    people: dict[str, dict] = {}
    for r in rows:
        person = people.setdefault(str(r["user_id"]), {"email": r["email"], "role": r["work_role"], "checks": {}})
        person["checks"][r["checkpoint"]] = r["answers"] or {}
    out, saved_total, compared = [], 0.0, 0
    for person in people.values():
        checks = person["checks"]
        latest_key = next((k for k in ("week8", "week4") if k in checks), None)
        baseline = _work_hours(checks.get("baseline", {}))
        latest = checks.get(latest_key, {}) if latest_key else {}
        now_work = _work_hours(latest)
        overhead = round(sum(latest.get(k, 0) for k in OVERHEAD), 1) if latest else None
        net = (round(baseline - (now_work + overhead), 1)
               if baseline is not None and now_work is not None and overhead is not None else None)
        if net is not None:
            saved_total += net
            compared += 1
        out.append({"email": person["email"], "role": person["role"], "baseline_hours": baseline,
                    "latest": latest_key, "latest_hours": now_work, "ondatrace_hours": overhead,
                    "net_saved_per_week": net, "setup_total": latest.get(SETUP[0]),
                    "stopped_chasing": latest.get(STOPPED[0])})
    return {"people": out, "compared": compared,
            "net_saved_per_week": round(saved_total, 1) if compared else None}
