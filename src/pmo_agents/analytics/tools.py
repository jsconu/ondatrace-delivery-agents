"""Server-side usage tracking: page views + time-per-page only, deliberately NOT client-side click
tracking -- adding real JS listeners across the whole app would be a second, more invasive
departure from this app's near-total zero-client-JS convention (the voice feature and the secret
game's own keystroke buffer are the only other exceptions, both narrowly scoped). Default ON, per
the user's own request ("default yes to share usage data... opt out if they want") --
users.analytics_opt_out defaults false, toggled via a plain account-level form
(webapp/routes/analytics_optout.py), not a client cookie, since tracking is keyed by account and
needs to follow a user across devices/browsers.

"Time spent on a page" is computed retroactively: each new page view closes out the user's most
recent still-open page_views row by setting duration_seconds to the gap between the two
timestamps. This means the very LAST page a user visits in a browsing session never gets a
closed-out duration -- a real, honest limitation of a no-JS approach (there's no unload/beacon
signal to close it out), documented here rather than worked around with new client-side code.
"""

from __future__ import annotations

import hashlib
import re

_ORG_ID_PATTERN = re.compile(r"^/orgs/([^/]+)")


def org_id_from_path(path: str) -> str | None:
    match = _ORG_ID_PATTERN.match(path)
    return match.group(1) if match else None


def resolve_user_id(conn, session_token: str) -> str | None:
    """A small, self-contained session lookup -- deliberately NOT importing from webapp.auth
    (this is a pmo_agents package; webapp depends on pmo_agents, never the reverse, matching this
    codebase's layering everywhere else). Used by the tracking middleware, which runs outside
    FastAPI's normal Depends() resolution and so can't reuse get_current_user directly."""
    token_digest = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
    row = conn.execute(
        "SELECT u.id FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token = %s AND s.expires_at > now()",
        (token_digest,),
    ).fetchone()
    return str(row["id"]) if row is not None else None


def record_page_view(conn, user_id: str, path: str) -> None:
    """No-op if the user has opted out -- checked fresh on every call (not cached), so opting out
    takes effect on the very next page view, not after some delay. Never raises on its own; the
    middleware that calls this wraps it in a try/except, since a tracking failure must never break
    the real page it's attached to."""
    row = conn.execute("SELECT analytics_opt_out FROM users WHERE id = %s", (user_id,)).fetchone()
    if row is None or row["analytics_opt_out"]:
        return

    conn.execute(
        "UPDATE page_views SET duration_seconds = EXTRACT(EPOCH FROM (now() - viewed_at)) "
        "WHERE id = (SELECT id FROM page_views WHERE user_id = %s AND duration_seconds IS NULL "
        "ORDER BY viewed_at DESC LIMIT 1)",
        (user_id,),
    )
    conn.execute(
        "INSERT INTO page_views (user_id, org_id, path) VALUES (%s, %s, %s)",
        (user_id, org_id_from_path(path), path),
    )


def set_analytics_opt_out(conn, user_id: str, opt_out: bool) -> None:
    conn.execute("UPDATE users SET analytics_opt_out = %s WHERE id = %s", (opt_out, user_id))


def fetch_usage_summary(conn, days: int = 30) -> dict:
    """Top pages by view count over the trailing window, plus total views and distinct active
    users -- everything an operator needs to answer "what's actually getting used.\""""
    rows = conn.execute(
        "SELECT path, count(*) AS views, avg(duration_seconds) AS avg_duration_seconds "
        "FROM page_views WHERE viewed_at > now() - (%s || ' days')::interval "
        "GROUP BY path ORDER BY views DESC LIMIT 25",
        (days,),
    ).fetchall()
    totals = conn.execute(
        "SELECT count(*) AS total_views, count(DISTINCT user_id) AS active_users "
        "FROM page_views WHERE viewed_at > now() - (%s || ' days')::interval",
        (days,),
    ).fetchone()
    return {
        "days": days,
        "total_views": totals["total_views"],
        "active_users": totals["active_users"],
        "top_pages": [dict(r) for r in rows],
    }


def fetch_attention_review_summary(conn, days: int = 30) -> dict:
    """Pilot usefulness + approximate review effort for Today item detail pages.

    Review time is deliberately conservative: page_views only closes a duration when the person
    navigates to another page, so the final page in a session is unmeasured. Sessions over 30 minutes
    are excluded from time statistics as likely idle/background tabs rather than active review.
    No source text, finding text, or private content is collected here.
    """
    timing = conn.execute(
        """
        SELECT
          count(*) FILTER (
            WHERE duration_seconds IS NOT NULL AND duration_seconds >= 0 AND duration_seconds <= 1800
          ) AS measured_reviews,
          avg(duration_seconds) FILTER (
            WHERE duration_seconds IS NOT NULL AND duration_seconds >= 0 AND duration_seconds <= 1800
          ) AS avg_review_seconds,
          percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_seconds) FILTER (
            WHERE duration_seconds IS NOT NULL AND duration_seconds >= 0 AND duration_seconds <= 1800
          ) AS median_review_seconds,
          count(*) FILTER (WHERE duration_seconds > 1800) AS long_sessions_excluded,
          count(*) FILTER (WHERE duration_seconds IS NULL) AS unclosed_views
        FROM page_views
        WHERE viewed_at > now() - (%s || ' days')::interval
          AND path LIKE '/orgs/%%/today/items/%%'
        """,
        (days,),
    ).fetchone()
    feedback = conn.execute(
        """
        SELECT
          count(*) AS total,
          count(*) FILTER (WHERE usefulness = 1) AS useful,
          count(*) FILTER (WHERE usefulness = -1) AS not_useful,
          count(DISTINCT user_id) AS users
        FROM attention_feedback
        WHERE updated_at > now() - (%s || ' days')::interval
        """,
        (days,),
    ).fetchone()
    outcomes = conn.execute(
        """
        SELECT COALESCE(metadata->>'status', 'other') AS status, count(*) AS event_count
        FROM pilot_events
        WHERE created_at > now() - (%s || ' days')::interval
          AND event_name = 'attention_finding_reviewed'
          AND COALESCE((metadata->>'undo')::boolean, false) = false
        GROUP BY COALESCE(metadata->>'status', 'other')
        ORDER BY event_count DESC, status
        """,
        (days,),
    ).fetchall()
    total_feedback = int(feedback["total"] or 0)
    useful = int(feedback["useful"] or 0)
    return {
        "days": days,
        "measured_reviews": int(timing["measured_reviews"] or 0),
        "avg_review_seconds": float(timing["avg_review_seconds"]) if timing["avg_review_seconds"] is not None else None,
        "median_review_seconds": float(timing["median_review_seconds"]) if timing["median_review_seconds"] is not None else None,
        "long_sessions_excluded": int(timing["long_sessions_excluded"] or 0),
        "unclosed_views": int(timing["unclosed_views"] or 0),
        "feedback_total": total_feedback,
        "useful": useful,
        "not_useful": int(feedback["not_useful"] or 0),
        "feedback_users": int(feedback["users"] or 0),
        "usefulness_rate": useful / total_feedback if total_feedback else None,
        "review_outcomes": [dict(r) for r in outcomes],
    }


def fetch_signal_classification_efficiency(conn, days: int = 30) -> dict:
    """How many Work Signal classifier calls exact-match reuse avoided.

    The source is existing worker job results, so this adds no new user tracking or source content.
    Older runs that predate reuse simply contribute zero to the new fields.
    """
    row = conn.execute(
        """
        SELECT
          count(*) AS runs,
          COALESCE(sum((result->>'messages_scanned')::int), 0) AS messages_scanned,
          COALESCE(sum((result->>'classifications_reused')::int), 0) AS reused,
          COALESCE(sum((result->>'ai_classifications')::int), 0) AS ai_classifications,
          COALESCE(sum((result->>'messages_deferred_for_ai_limit')::int), 0) AS deferred
        FROM job_runs
        WHERE job_name='signal_scan'
          AND started_at > now() - (%s || ' days')::interval
        """,
        (days,),
    ).fetchone()
    reused = int(row['reused'] or 0)
    ai = int(row['ai_classifications'] or 0)
    classified = reused + ai
    return {
        'days': days,
        'runs': int(row['runs'] or 0),
        'messages_scanned': int(row['messages_scanned'] or 0),
        'classifications_reused': reused,
        'ai_classifications': ai,
        'messages_deferred_for_ai_limit': int(row['deferred'] or 0),
        'reuse_rate': reused / classified if classified else None,
        'model_calls_avoided': reused,
    }


def fetch_demographics_summary(conn) -> dict:
    """Reuses what's already collected -- role breakdown (from onboarding, Phase 52) and org
    size -- no new personal-data collection, per the confirmed scope."""
    roles = conn.execute(
        "SELECT coalesce(role_category, 'unspecified') AS role_category, count(*) AS user_count "
        "FROM users GROUP BY role_category ORDER BY user_count DESC"
    ).fetchall()
    org_sizes = conn.execute(
        "SELECT o.id, o.name, count(uo.user_id) AS member_count FROM orgs o "
        "LEFT JOIN user_orgs uo ON uo.org_id = o.id GROUP BY o.id, o.name ORDER BY member_count DESC"
    ).fetchall()
    counts = conn.execute(
        "SELECT count(*) FILTER (WHERE analytics_opt_out) AS opted_out, count(*) AS total_users "
        "FROM users"
    ).fetchone()
    return {
        "roles": [dict(r) for r in roles],
        "org_sizes": [dict(r) for r in org_sizes],
        "opted_out": counts["opted_out"],
        "total_users": counts["total_users"],
    }


def fetch_billing_summary(conn) -> list[dict]:
    """Per-org billing status -- reuses the existing org_entitlements/orgs.stripe_customer_id data
    (Phase 40) rather than tracking anything new."""
    rows = conn.execute(
        "SELECT o.id, o.name, (o.stripe_customer_id IS NOT NULL) AS has_billing, "
        "count(oe.agent_name) FILTER (WHERE oe.enabled) AS active_agent_count "
        "FROM orgs o LEFT JOIN org_entitlements oe ON oe.org_id = o.id "
        "GROUP BY o.id, o.name, o.stripe_customer_id ORDER BY o.name"
    ).fetchall()
    return [dict(r) for r in rows]


def record_pilot_event(
    conn,
    *,
    org_id: str,
    user_id: str,
    event_name: str,
    entity_type: str | None = None,
    entity_id: str | None = None,
    metadata: dict | None = None,
) -> None:
    """Record only a small set of product-learning milestones, respecting analytics opt-out."""
    import json

    row = conn.execute(
        "SELECT analytics_opt_out FROM users WHERE id = %s",
        (user_id,),
    ).fetchone()
    if row is None or row["analytics_opt_out"]:
        return

    conn.execute(
        """
        INSERT INTO pilot_events (
          org_id, user_id, event_name, entity_type, entity_id, metadata
        )
        VALUES (%s, %s, %s, %s, %s, %s::jsonb)
        """,
        (
            org_id,
            user_id,
            event_name,
            entity_type,
            entity_id,
            json.dumps(metadata or {}),
        ),
    )


def fetch_finding_quality(conn, days: int = 30) -> list[dict]:
    """How members rated each kind of finding in the window: the live false-alarm rate.

    One row per kind: ratings (useful / not useful) and "this is wrong" reports (it's wrong, wrong project, already
    handled, not relevant). "Not a priority" is left out: the finding is right, just not urgent. Counts only,
    never names or text. The rate is the share of ratings and reports that say the finding was not useful or wrong.
    """
    rows = conn.execute(
        """
        WITH rated AS (
          SELECT attention_kind AS kind,
                 count(*) FILTER (WHERE usefulness = 1) AS useful,
                 count(*) FILTER (WHERE usefulness = -1) AS not_useful
          FROM attention_feedback
          WHERE item_type = 'finding' AND updated_at > now() - (%(d)s || ' days')::interval GROUP BY 1),
        reported AS (
          SELECT coalesce(pf.finding_type, 'unknown') AS kind, count(*) AS wrong
          FROM result_feedback f LEFT JOIN portfolio_findings pf ON pf.id::text = f.item_id::text
          WHERE f.item_type = 'finding' AND f.reason IN ('wrong', 'wrong_project', 'already_handled', 'not_relevant')
            AND f.created_at > now() - (%(d)s || ' days')::interval GROUP BY 1)
        SELECT coalesce(r.kind, w.kind) AS kind, coalesce(r.useful, 0) AS useful,
               coalesce(r.not_useful, 0) AS not_useful, coalesce(w.wrong, 0) AS wrong
        FROM rated r FULL JOIN reported w ON w.kind = r.kind ORDER BY 1
        """,
        {"d": days},
    ).fetchall()
    out = []
    for r in rows:
        bad = r["not_useful"] + r["wrong"]
        total = r["useful"] + bad
        out.append({"kind": r["kind"], "useful": r["useful"], "not_useful": r["not_useful"], "wrong": r["wrong"],
                    "false_alarm_rate": round(100 * bad / total) if total else None})
    return out


def fetch_lite_funnel(conn, days: int = 30) -> dict:
    """Counts of accounts at each step from Lite to Team, for accounts that started Lite in the window.

    Counts only: no names, emails or evidence text. Every row in org_account_plans began as an opt-in Lite
    account, so plan 'solo' or 'team' there means the account upgraded. "Opened checkout" means a Stripe customer exists,
    which is created when the owner first opens the checkout page, so it can include people who did not pay.
    """
    row = conn.execute(
        """
        SELECT count(*) AS started,
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM projects p
                                              WHERE p.org_id = a.org_id AND p.status <> 'draft')) AS made_project,
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM lite_evidence_monthly_usage u
                                              WHERE u.org_id = a.org_id AND u.submission_count > 0)) AS saved_evidence,
               count(*) FILTER (WHERE o.stripe_customer_id IS NOT NULL) AS opened_checkout,
               count(*) FILTER (WHERE a.plan IN ('solo', 'team')) AS upgraded
        FROM org_account_plans a JOIN orgs o ON o.id = a.org_id
        WHERE a.created_at > now() - (%s || ' days')::interval
        """,
        (days,),
    ).fetchone()
    labels = [("started", "Started Lite"), ("made_project", "Created a project"),
              ("saved_evidence", "Saved evidence from Claude"), ("opened_checkout", "Opened checkout"),
              ("upgraded", "Upgraded to Solo or Team")]
    steps = [{"label": label, "count": row[key]} for key, label in labels]
    return {"days": days, "steps": steps}


def fetch_pilot_event_summary(conn, days: int = 30) -> dict:
    rows = conn.execute(
        """
        SELECT event_name, count(*) AS event_count, count(DISTINCT user_id) AS users
        FROM pilot_events
        WHERE created_at > now() - (%s || ' days')::interval
        GROUP BY event_name
        ORDER BY event_count DESC, event_name
        """,
        (days,),
    ).fetchall()
    orgs = conn.execute(
        """
        SELECT o.name,
               count(pe.id) AS event_count,
               count(DISTINCT pe.user_id) AS users
        FROM orgs o
        LEFT JOIN pilot_events pe
          ON pe.org_id = o.id
         AND pe.created_at > now() - (%s || ' days')::interval
        WHERE o.is_pilot = true
        GROUP BY o.id, o.name
        ORDER BY event_count DESC, o.name
        """,
        (days,),
    ).fetchall()
    return {
        "days": days,
        "events": [dict(r) for r in rows],
        "pilot_orgs": [dict(r) for r in orgs],
    }
