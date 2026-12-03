"""Storing and reading coaching reviews. Every read is scoped to one person in one org: coaching is
private to its owner (migration 070)."""

from __future__ import annotations

from psycopg.types.json import Jsonb

from pmo_agents.coaching import rubric
from pmo_agents.coaching.agent import CoachingResult

DAILY_LIMIT = 20


def save_review(conn, org_id: str, user_id: str, result: CoachingResult) -> str:
    row = conn.execute(
        "INSERT INTO coaching_reviews (org_id, user_id, source_type, title, speaker_name, summary, focus, "
        "ratings, moments, stats) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (org_id, user_id, result.source_type, result.title, result.speaker_name, result.summary, result.focus,
         Jsonb(result.ratings), Jsonb(result.moments), Jsonb(result.stats) if result.stats else None),
    ).fetchone()
    return str(row["id"])


def reviews_today(conn, org_id: str, user_id: str) -> int:
    return conn.execute(
        "SELECT count(*) AS n FROM coaching_reviews WHERE org_id = %s AND user_id = %s "
        "AND created_at > now() - interval '1 day'",
        (org_id, user_id),
    ).fetchone()["n"]


def list_reviews(conn, org_id: str, user_id: str, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        "SELECT id, source_type, title, summary, ratings, created_at, jsonb_array_length(moments) AS moment_count "
        "FROM coaching_reviews WHERE org_id = %s AND user_id = %s ORDER BY created_at DESC LIMIT %s",
        (org_id, user_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_review(conn, org_id: str, user_id: str, review_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM coaching_reviews WHERE id = %s AND org_id = %s AND user_id = %s",
        (review_id, org_id, user_id),
    ).fetchone()
    return dict(row) if row else None


def delete_review(conn, org_id: str, user_id: str, review_id: str) -> bool:
    result = conn.execute(
        "DELETE FROM coaching_reviews WHERE id = %s AND org_id = %s AND user_id = %s",
        (review_id, org_id, user_id),
    )
    return result.rowcount > 0


def rating_overview(conn, org_id: str, user_id: str, days: int = 30) -> list[dict]:
    """Per category: the average score over the person's reviews in the last `days`, how many
    reviews it rests on, and the previous period's average for a trend. Categories with no
    rating yet are included with score None."""
    rows = conn.execute(
        """
        SELECT r.key AS category,
               avg((r.value->>'score')::int) FILTER (WHERE c.created_at > now() - make_interval(days => %s)) AS recent,
               count(*) FILTER (WHERE c.created_at > now() - make_interval(days => %s)) AS n,
               avg((r.value->>'score')::int) FILTER (
                 WHERE c.created_at <= now() - make_interval(days => %s)
                   AND c.created_at > now() - make_interval(days => %s)) AS previous
        FROM coaching_reviews c, jsonb_each(c.ratings) r
        WHERE c.org_id = %s AND c.user_id = %s
        GROUP BY r.key
        """,
        (days, days, days, days * 2, org_id, user_id),
    ).fetchall()
    by_cat = {r["category"]: r for r in rows}
    overview = []
    for key, cat in rubric.CATEGORIES.items():
        r = by_cat.get(key)
        recent = round(float(r["recent"]), 1) if r and r["recent"] is not None else None
        previous = round(float(r["previous"]), 1) if r and r["previous"] is not None else None
        overview.append({
            "category": key, "name": cat["name"], "looks_like": cat["looks_like"],
            "score": recent, "label": rubric.SCORE_LABELS.get(round(recent)) if recent else None,
            "reviews": r["n"] if r else 0, "previous": previous,
        })
    return overview
