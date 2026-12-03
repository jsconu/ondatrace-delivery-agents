"""Shared Jinja2Templates instance for every route file. Centralized (rather than each route file
constructing its own, as before auth existed) so a context processor can inject the logged-in user
into every template without adding it to ~10 routes' context dicts by hand.
"""

from __future__ import annotations

import random
import re
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

from pmo_agents.pilot_scope import paused as pilot_paused
from pmo_agents.pilot_setup import ROLE_NAMES
from pmo_agents.secret_game.trigger import TRIGGER_WORDS

_POST_FORM_RE = re.compile(r'(<form\b[^>]*\bmethod=["\']post["\'][^>]*>)', re.IGNORECASE)


class CSRFInjectingTemplates(Jinja2Templates):
    """Every <form method="post"> in the rendered HTML gets a hidden csrf_token field injected
    automatically -- a deliberate, documented trade-off (see webapp/csrf.py's own module
    docstring) that protects all ~86 existing POST forms across ~40 templates without editing
    each one by hand. The token itself comes from request.state.csrf_token, set by
    webapp.csrf.csrf_middleware before any route (and therefore any template render) runs."""

    def TemplateResponse(self, *args, **kwargs):
        response = super().TemplateResponse(*args, **kwargs)
        request = args[0] if args and isinstance(args[0], Request) else kwargs.get("request")
        token = getattr(getattr(request, "state", None), "csrf_token", None)
        if token and isinstance(response.body, (bytes, bytearray)):
            hidden_field = f'<input type="hidden" name="csrf_token" value="{token}">'
            text = response.body.decode("utf-8")
            new_text = _POST_FORM_RE.sub(lambda m: m.group(1) + hidden_field, text)
            if new_text != text:
                new_body = new_text.encode("utf-8")
                response.body = new_body
                response.headers["content-length"] = str(len(new_body))
        return response


def _inject_secret_trigger(request: Request) -> dict:
    """Picks a fresh, random magic word on every single render (not once per session) -- the
    whole point of "randomize what triggers it" is that the same word isn't guaranteed to work
    twice in a row, so there's nothing stable for someone to simply share. base.html's shared
    inline script reads this off a data-attribute and buffers exactly that many keystrokes,
    ignoring input while focus is inside a form field so normal typing is never disrupted."""
    if pilot_paused("easter_eggs"):
        return {"secret_trigger_word": ""}
    return {"secret_trigger_word": random.choice(TRIGGER_WORDS)}


def _inject_theme(request: Request) -> dict:
    """Client's chosen light/dark theme, from the `theme` cookie set by webapp/routes/theme.py.
    Defaults to "light" -- no cookie means the user has never toggled it."""
    return {"theme": request.cookies.get("theme", "light")}


def _inject_text_size(request: Request) -> dict:
    """Client's chosen text size, from the `text_size` cookie set by webapp/routes/text_size.py
    (Phase 39). Defaults to "normal" -- no cookie means the user has never toggled it."""
    return {"text_size": request.cookies.get("text_size", "normal")}


def _inject_send_mode(request: Request) -> dict:
    """Client's chosen chat send behavior, from the `send_mode` cookie set by
    webapp/routes/send_mode.py (Phase 52). Defaults to "click" -- today's unchanged behavior for
    anyone who never toggles it."""
    return {"send_mode": request.cookies.get("send_mode", "click")}


def humanize_status(value: str | None) -> str:
    """snake_case enum value -> "Title Case With Spaces" for display (e.g. "on_track" -> "On
    Track", "stale_no_recent_data" -> "Stale No Recent Data"). A general-purpose Jinja filter --
    no equivalent existed before (the closest precedent, ranking.html's own inline
    `|replace("_", " ")|capitalize`, only capitalizes the first word). Registered once here so
    every template can reuse it instead of re-deriving the same inline chain."""
    if not value:
        return ""
    return value.replace("_", " ").title()


def _inject_request_state_context(request: Request) -> dict:
    """Consolidates every context processor that does nothing but read a value someone else
    already stashed on request.state and hand it to the template verbatim -- previously 6
    separate one-purpose functions (_inject_user, _inject_user_level, _inject_billing_warning,
    _inject_header_skyline x2, _inject_org_membership, _inject_csrf_token), each a 1-4 line
    `return {"key": getattr(request.state, "key", default)}`. Consolidated here as a single flat
    dict (never a nested namespace) so every existing template reference -- {{ user }},
    {{ org_membership }}, {{ csrf_token }}, etc., across ~40 templates -- keeps working completely
    unchanged; a nested shape (e.g. {{ ctx.user }}) would have forced updating every one of them
    for a purely cosmetic reorganization.

    Deliberately does NOT absorb _inject_theme/_inject_text_size/_inject_send_mode (those read
    request.cookies, a genuinely different source the "stash-and-read" name specifically refers
    to -- request.state, not cookies generally) or _inject_secret_trigger/_inject_sensei (both
    contain real business logic beyond a pure passthrough: a random pick, and page-key/tier/
    scenario computation, respectively).

    Each key's origin, preserved from the functions this replaces:
    - user: webapp/auth.py::get_current_user.
    - billing_warning: webapp/auth.py::require_org_access, when the current org has no
      stripe_customer_id yet (Phase 40) -- the legacy-billing-setup banner.
    - header_skyline, header_skyline_overflow: webapp/auth.py::require_org_access -- the header's
      real per-project skyline (webapp/header_skyline.py), distinct from the mascot theme build
      tied to the viewing user's own points. Both None on a page with no org_id in scope.
    - org_membership: webapp/auth.py::require_org_access -- the viewing user's real Owner/Member
      status for the CURRENT org (distinct from the site-wide is_operator flag, which has its own
      separate admin-only surfaces), plus the two per-member area toggles already resolved against
      any Owner/operator bypass -- so a template can decide what to SHOW using the exact same
      effective-access booleans require_org_access itself enforces. None with no org_id in scope.
    - csrf_token: webapp.csrf.csrf_middleware, before any route runs. CSRFInjectingTemplates
      already embeds this into every rendered POST form automatically -- exposed here too so a
      template needing it directly (e.g. help_voice.html's JS-driven multipart upload, which has
      no <form> for the injector to find) can reference {{ csrf_token }} explicitly.
    """
    state = request.state
    return {
        "user": getattr(state, "user", None),
        "billing_warning": getattr(state, "billing_warning", None),
        "header_skyline": getattr(state, "header_skyline", None),
        "header_skyline_overflow": getattr(state, "header_skyline_overflow", 0),
        "org_membership": getattr(state, "org_membership", None),
        # The organization's plan (pmo_agents/plan.py): `plan` on org pages, `nav_plan` where only the sidebar knows the org.
        "plan": getattr(state, "plan", None),
        "nav_plan": getattr(state, "nav_plan", None),
        "attention_count": getattr(state, "attention_count", 0),
        # The sidebar's organization on pages with none in their address (webapp/auth.py::_set_nav_org).
        "nav_org_id": getattr(state, "nav_org_id", None),
        "nav_membership": getattr(state, "nav_membership", None),
        "nav_org_count": getattr(state, "nav_org_count", 0),
        "csrf_token": getattr(state, "csrf_token", None),
    }


def _inject_simulated_ai(request: Request) -> dict:
    """While either AI tier is the rule-based stand-in (pmo_agents/llm_simulated.py), every page
    says so, so nobody mistakes its rule output for a model's findings."""
    from pmo_agents.config import settings
    from pmo_agents.llm_router import simulated
    return {"simulated_ai": simulated(), "voice_enabled": settings.voice_enabled}


templates = CSRFInjectingTemplates(
    directory=Path(__file__).parent / "templates",
    context_processors=[
        _inject_request_state_context, _inject_theme, _inject_text_size, _inject_send_mode,
        _inject_secret_trigger, _inject_simulated_ai,
    ],
)
templates.env.filters["humanize_status"] = humanize_status
# paused("coaching"): whether a feature is paused for the pilot, so pages leave out links to it.
templates.env.globals["paused"] = pilot_paused
templates.env.globals["role_names"] = ROLE_NAMES


def _signup_open() -> bool:
    """Whether anyone can create an account at /signup right now (settings.signup_enabled)."""
    from pmo_agents.config import settings
    return settings.signup_enabled or settings.signup_lite_enabled


templates.env.globals["signup_open"] = _signup_open


def _server_ai_on() -> bool:
    """Whether Ondatrace runs its own AI (settings.server_ai_enabled). Off means each person's Claude does
    the reading and analysis, so pages leave out analysis schedules, AI cost and usage."""
    from pmo_agents.config import settings
    return settings.server_ai_enabled


templates.env.globals["server_ai_on"] = _server_ai_on

# The one prompt a free account pastes into Claude, wherever a page shows it (pmo_agents/lite_setup.py).
from pmo_agents.lite_setup import PROMPT_FIRST_UPDATE as _claude_prompt  # noqa: E402

templates.env.globals["claude_prompt"] = _claude_prompt


def format_when(value) -> str:
    """A database timestamp for people: "Sep 26, 2026, 1:40 PM UTC" instead of the raw
    "2026-09-26 13:40:34.285234+00:00". Shown in UTC with the zone named, since pages do not know the
    viewer's timezone. Dates and anything else pass through unchanged; a missing value is "—"."""
    if value is None:
        return "—"
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
        hour = value.strftime("%I").lstrip("0") or "12"
        suffix = " UTC" if value.tzinfo is not None else ""
        return f"{value.strftime('%b')} {value.day}, {value.year}, {hour}:{value.strftime('%M %p')}{suffix}"
    return str(value)


templates.env.filters["when"] = format_when


def days_ago(value) -> int:
    """Whole days since a timestamp (0 for today, a missing value, or a time in the future)."""
    if not isinstance(value, datetime):
        return 0
    now = datetime.now(value.tzinfo) if value.tzinfo is not None else datetime.now()
    return max(0, (now - value).days)


templates.env.filters["days_ago"] = days_ago


def format_day(value) -> str:
    """A calendar date for people: "Oct 13, 2026" instead of "2026-10-13". Accepts a date or an
    ISO date string; anything else passes through unchanged, and a missing value is "—"."""
    if value is None or value == "":
        return "—"
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            return value
    if isinstance(value, date):
        return f"{value.strftime('%b')} {value.day}, {value.year}"
    return str(value)


templates.env.filters["day"] = format_day


def format_money(value) -> str:
    """A dollar amount at a glance: "$950", "$64K", "$1.2M". A missing value is "—"."""
    if value is None:
        return "—"
    amount = float(value)
    if abs(amount) >= 1_000_000:
        return f"${amount / 1_000_000:.2f}".rstrip("0").rstrip(".") + "M"
    if abs(amount) >= 1_000:
        return f"${amount / 1_000:.0f}K"
    return f"${amount:.0f}"


templates.env.filters["money"] = format_money

# Tool marks for evidence and Today chips (templates/_source_mark.html).
from pmo_agents.source_marks import TOOLS as _SOURCE_TOOLS  # noqa: E402
templates.env.globals["source_tools"] = _SOURCE_TOOLS
