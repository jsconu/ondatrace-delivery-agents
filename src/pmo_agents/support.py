"""Reviewed product help shared by browser and MCP without model or database calls."""
import re
from urllib.parse import quote, urlsplit

ARTICLES = (
    {"id": "connect", "title": "Connect a project source", "keywords": "connect connector jira teams outlook slack setup claude",
     "steps": ["Add Ondatrace to Claude at https://app.ondatrace.com/mcp, then connect your tools (Slack, email, Jira and so on) in Claude itself.",
               "Ask Claude to check those tools for news about your project and save what matters to Ondatrace.",
               "If your company blocks a tool's connection in Claude, ask its administrator. Ondatrace only sees what your Claude saves."]},
    {"id": "freshness", "title": "An update is missing or stale", "keywords": "sync stale missing message update waiting triage date",
     "steps": ["Ondatrace only has what your Claude saved. Ask Claude to check your tools for the project again.",
               "Open the project page and look at the saved updates and their dates. Saved updates are removed after 30 days.",
               "A proposed date needs review before it becomes an approved change. If something is still missing, report which tool it came from and roughly when."]},
    {"id": "review", "title": "Review evidence and a proposal", "keywords": "evidence proposal approval approve decision risk attention change",
     "steps": ["Open the item on Today and inspect its evidence.",
               "Compare the current and proposed values before approving.",
               "If the evidence is unavailable or does not support the change, defer it and contact the project lead."]},
    {"id": "reports", "title": "Find a portfolio or status report", "keywords": "report portfolio status export pdf word director",
     "steps": ["Open My project for your project's health and what Claude found, or Portfolio on a Team plan.",
               "Check the reporting period and distinguish pending proposals from approved decisions.",
               "If a page is missing, check your plan: the free plan is one person and one project, and Portfolio is part of Team."]},
    {"id": "access", "title": "Sign-in and access problems", "keywords": "login password sign in access permission mfa account",
     "steps": ["Use Forgot password on the sign-in page to get a reset email.",
               "If that doesn't work, use the contact details on this page.",
               "Never send passwords, MFA codes, API keys or patient information to support."]},
)


def product_help(query="", *, email="", portal_url=""):
    """Static help and configured links. Opening a link never claims to file a ticket."""
    query = query.strip()[:300]
    words = set(re.findall(r"[a-z0-9]+", query.lower())) - {"a", "the", "how", "do", "i", "my", "is", "to"}
    ranked = [(len(words & set((a["title"] + " " + a["keywords"]).lower().split())), a) for a in ARTICLES]
    matches = sorted((entry for entry in ranked if entry[0]), key=lambda entry: -entry[0])
    articles = [dict(a) for _, a in matches[:3]] if words else [dict(a) for a in ARTICLES]
    email = email.strip()
    email_ok = re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", email)
    try:
        portal = urlsplit(portal_url.strip())
        portal.port  # Validate malformed/out-of-range ports too; this property can raise ValueError.
        portal_ok = (portal.scheme == "https" and bool(portal.hostname)
                     and portal.username is None and portal.password is None)
    except ValueError:
        portal_ok = False
    return {
        "query": query, "articles": [{**a, "path": "/support#" + a["id"]} for a in articles], "matched": bool(articles),
        "support_email": email if email_ok else "",
        "email_url": "mailto:" + quote(email, safe="@") if email_ok else "",
        "portal_url": portal_url.strip() if portal_ok else "",
        "ticket_created": False,
        "notice": "Use the support portal or send an email to report an issue. Opening a link does not confirm delivery. Keep the confirmation from the support service.",
    }
