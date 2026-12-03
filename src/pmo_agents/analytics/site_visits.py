"""Website visit counts for ondatrace.com and the app's public pages, with no cookies.

The homepage (GitHub Pages) sends a small beacon to the app for each page view; the app records its own
signup and sign-in pages directly, plus a few signup steps (form sent, which check failed, account created,
email confirmed). The two sides line up because both are counted by this app from the same request details.

A visitor is a daily code, not a person: a hash of a random salt for the day, the IP address and the browser
string. Salts older than yesterday are deleted, so after that nobody (us included) can work out which
address a code came from, and the same person gets a new code each day. The IP address itself, the full
referring URL and query strings are never stored. Bots that say they are bots are skipped.

Signed-in usage inside the app stays in page_views (tools.py), which keeps its own opt-out.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
import secrets
from urllib.parse import urlsplit

SITES = ("home", "app")
_BOT = re.compile(
    r"bot|crawl|spider|slurp|preview|headless|python|curl|wget|httpx|okhttp|java/|go-http|monitor|uptime|"
    r"lighthouse|pingdom|facebookexternalhit|scan|axios|node-fetch",
    re.IGNORECASE,
)
_REF = re.compile(r"[^a-z0-9_\-/]")
_MAX_TEXT = 100


def is_excluded(ip: str) -> bool:
    """The owner's own addresses (settings.site_visits_exclude_ips) are never counted."""
    from pmo_agents.config import settings

    ranges = [r.strip() for r in (settings.site_visits_exclude_ips or "").split(",") if r.strip()]
    if not ranges:
        return False
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for entry in ranges:
        try:
            if address in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


def is_bot(user_agent: str) -> bool:
    return not user_agent or bool(_BOT.search(user_agent))


def device_for(user_agent: str) -> str:
    if re.search(r"iPad|Tablet", user_agent, re.IGNORECASE):
        return "tablet"
    if re.search(r"Mobi|Android|iPhone", user_agent, re.IGNORECASE):
        return "mobile"
    return "desktop"


def referrer_host(referrer: str | None) -> str | None:
    """Only the site name: 'www.linkedin.com', never the path or query, which can hold ids."""
    if not referrer:
        return None
    try:
        host = urlsplit(referrer).hostname
    except ValueError:
        return None
    return host[:_MAX_TEXT].lower() if host else None


def clean_path(path: str | None) -> str | None:
    if not path or not path.startswith("/"):
        return None
    path = path.split("?", 1)[0].split("#", 1)[0]
    return path[:200]


def clean_ref(value: str | None) -> str | None:
    if not value:
        return None
    value = _REF.sub("", value.lower())[:60]
    return value or None


def _short(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()[:_MAX_TEXT]
    return value or None


def _today_salt(conn) -> str:
    conn.execute("DELETE FROM site_visit_salts WHERE day < current_date - 1")
    conn.execute(
        "INSERT INTO site_visit_salts (day, salt) VALUES (current_date, %s) ON CONFLICT (day) DO NOTHING",
        (secrets.token_hex(16),),
    )
    return conn.execute("SELECT salt FROM site_visit_salts WHERE day = current_date").fetchone()["salt"]


def visitor_code(conn, ip: str, user_agent: str) -> str:
    salt = _today_salt(conn)
    return hashlib.sha256(f"{salt}|{ip}|{user_agent}".encode()).hexdigest()[:16]


def record(
    conn, *, site: str, path: str, ip: str, user_agent: str, event: str = "view",
    referrer: str | None = None, utm_source: str | None = None, utm_medium: str | None = None,
    utm_campaign: str | None = None, ref: str | None = None, detail: str | None = None,
) -> bool:
    """Record one visit or signup step. Returns False (and records nothing) for bots and bad input."""
    path = clean_path(path)
    if site not in SITES or path is None or is_bot(user_agent) or is_excluded(ip):
        return False
    conn.execute(
        """
        INSERT INTO site_visits (site, event, path, visitor, referrer_host, utm_source, utm_medium,
                                 utm_campaign, ref, device, detail)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (site, event[:40], path, visitor_code(conn, ip, user_agent), referrer_host(referrer),
         _short(utm_source), _short(utm_medium), _short(utm_campaign), clean_ref(ref),
         device_for(user_agent), _short(detail)),
    )
    return True


# --- Reports ---------------------------------------------------------------------------------------

_WINDOW = "visited_at > now() - (%(d)s || ' days')::interval"
HOME_HOSTS = ("ondatrace.com", "www.ondatrace.com")
OWN_HOSTS = (*HOME_HOSTS, "app.ondatrace.com")

# Whether a signup-page visitor came through ondatrace.com: the site's beacon counted them that day, or they
# clicked a signup link on the site (the referrer says so even when a blocker stopped the beacon). The ?ref=
# tag on a signup link is not enough on its own: it stays on the link when someone copies or shares it.
_PER_VISITOR = f"""
    SELECT visitor,
           bool_or(site = 'home') AS saw_home,
           bool_or(site = 'home') OR bool_or(site = 'app' AND event = 'view' AND path = '/signup'
                                             AND referrer_host = ANY(%(home)s)) AS via_site,
           bool_or(site = 'app' AND event = 'view' AND path = '/signup') AS opened,
           bool_or(event = 'signup_submit') AS sent,
           bool_or(event = 'signup_created') AS created
    FROM site_visits WHERE {_WINDOW} GROUP BY visitor"""


def share(n: int, of: int) -> str:
    """'12%' of the step before; 'under 1%' rather than a misleading '0%' when a few did get through."""
    if not of:
        return "-"
    pct = 100 * n / of
    return "under 1%" if 0 < pct < 1 else f"{round(pct)}%"

SIGNUP_ERRORS = {
    "email": "Email not valid",
    "password": "Password too short",
    "name": "Workspace name missing or too long",
    "terms": "Terms box not ticked",
    "privacy": "Privacy box not ticked",
    "exists": "Email already has an account",
}


def fetch_site_summary(conn, days: int = 30) -> dict:
    """Visitors, pages, where people came from, and the signup funnel. Counts only."""
    p = {"d": days, "own": list(OWN_HOSTS), "home": list(HOME_HOSTS)}
    totals = {
        r["site"]: dict(r) for r in conn.execute(
            f"SELECT site, count(DISTINCT visitor) AS visitors, count(*) AS views FROM site_visits "
            f"WHERE {_WINDOW} AND event = 'view' GROUP BY site", p).fetchall()
    }
    for site in SITES:
        totals.setdefault(site, {"site": site, "visitors": 0, "views": 0})

    pages = conn.execute(
        f"SELECT site, path, count(DISTINCT visitor) AS visitors, count(*) AS views FROM site_visits "
        f"WHERE {_WINDOW} AND event = 'view' GROUP BY site, path ORDER BY views DESC LIMIT 20", p).fetchall()

    sources = conn.execute(
        f"""
        WITH first_view AS (
          SELECT DISTINCT ON (visitor) visitor,
                 coalesce(CASE WHEN utm_source IS NOT NULL THEN 'utm: ' || utm_source END,
                          CASE WHEN referrer_host IS NOT NULL AND NOT (referrer_host = ANY(%(own)s))
                               THEN referrer_host END,
                          'direct or unknown') AS source
          FROM site_visits WHERE {_WINDOW} AND event = 'view'
          ORDER BY visitor, visited_at)
        SELECT f.source, count(*) AS visitors,
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM site_visits s WHERE s.visitor = f.visitor
                                              AND s.event = 'view' AND s.site = 'app' AND s.path = '/signup'))
                 AS reached_signup,
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM site_visits s WHERE s.visitor = f.visitor
                                              AND s.event = 'signup_created')) AS signed_up
        FROM first_view f GROUP BY f.source ORDER BY visitors DESC LIMIT 15
        """, p).fetchall()

    # Most signup visitors never see ondatrace.com (ads link straight to the signup page), so the steps are
    # split by path instead of starting from the site's visitor count.
    steps = (("Opened the signup page", "opened"), ("Sent the signup form", "sent"), ("Created an account", "created"))
    counts = conn.execute(
        f"WITH per AS ({_PER_VISITOR}) SELECT count(*) FILTER (WHERE saw_home AND opened) AS home_to_signup, "
        + ", ".join(f"count(*) FILTER (WHERE {k}) AS {k}, count(*) FILTER (WHERE {k} AND via_site) AS {k}_site"
                    for _, k in steps)
        + " FROM per", p).fetchone()
    funnel = []
    for label, key in steps:
        n, via_site = counts[key], counts[f"{key}_site"]
        funnel.append({"label": label, "visitors": n, "via_site": via_site, "direct": n - via_site,
                       "of_before": share(n, funnel[-1]["visitors"]) if funnel else None})
    started = conn.execute(
        "SELECT min(visited_at) AS first, min(visited_at) > now() - (%(d)s || ' days')::interval AS partial "
        "FROM site_visits", p).fetchone()
    counting_since = f"{started['first']:%b} {started['first'].day}" if started["partial"] else None
    verified = conn.execute(
        f"SELECT count(*) AS n FROM site_visits WHERE {_WINDOW} AND event = 'email_verified'", p
    ).fetchone()["n"]

    errors = conn.execute(
        f"SELECT detail, count(*) AS times, count(DISTINCT visitor) AS visitors FROM site_visits "
        f"WHERE {_WINDOW} AND event = 'signup_error' GROUP BY detail ORDER BY times DESC", p).fetchall()

    signup_refs = conn.execute(
        f"""WITH per AS ({_PER_VISITOR}),
            tagged AS (
              SELECT s.ref, s.visitor,
                     bool_or(per.saw_home OR coalesce(s.referrer_host = ANY(%(home)s), false)) AS on_site
              FROM site_visits s JOIN per USING (visitor)
              WHERE s.visited_at > now() - (%(d)s || ' days')::interval AND s.site = 'app' AND s.event = 'view' AND s.path = '/signup' AND s.ref IS NOT NULL
              GROUP BY s.ref, s.visitor)
            SELECT ref, count(*) FILTER (WHERE on_site) AS on_site, count(*) FILTER (WHERE NOT on_site) AS elsewhere
            FROM tagged GROUP BY ref ORDER BY count(*) DESC, ref LIMIT 15""", p).fetchall()

    devices = conn.execute(
        f"SELECT device, count(DISTINCT visitor) AS visitors FROM site_visits WHERE {_WINDOW} AND event = 'view' "
        f"GROUP BY device ORDER BY visitors DESC", p).fetchall()

    daily = conn.execute(
        f"""SELECT visited_at::date AS day,
                   count(DISTINCT visitor) FILTER (WHERE site = 'home' AND event = 'view') AS home_visitors,
                   count(DISTINCT visitor) FILTER (WHERE site = 'app' AND event = 'view' AND path = '/signup')
                     AS signup_visitors,
                   count(DISTINCT visitor) FILTER (WHERE event = 'signup_created') AS accounts
            FROM site_visits WHERE {_WINDOW} GROUP BY 1 ORDER BY 1 DESC LIMIT 31""", p).fetchall()

    return {
        "days": days,
        "home": totals["home"],
        "app": totals["app"],
        "counting_since": counting_since,
        "funnel": funnel,
        "home_to_signup": counts["home_to_signup"],
        "email_verified": verified,
        "errors": [{"label": SIGNUP_ERRORS.get(r["detail"], r["detail"] or "other"), "times": r["times"],
                    "visitors": r["visitors"]} for r in errors],
        "pages": [dict(r) for r in pages],
        "sources": [dict(r) for r in sources],
        "signup_refs": [dict(r) for r in signup_refs],
        "devices": [dict(r) for r in devices],
        "daily": [dict(r) for r in daily],
    }
