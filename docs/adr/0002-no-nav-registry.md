# No shared nav registry for main.py/base.html

An architecture review flagged `main.py`'s router-registration list and `base.html`'s org-nav
block as duplicating "what pages exist," proposing a `NAV_ENTRIES` registry (path, router, label,
active-nav key) that both would render from. We checked the claim directly before building
anything: only 4 of `main.py`'s 46 registered routers correspond to anything in the persistent
nav at all — the other 42 are reached via links from other pages, not top-level navigation — and
`main.py` already has one documented, load-bearing route-ordering constraint (`project_import`
before `projects`, since Starlette matches routes in registration order) that a registry-driven
auto-discovery mechanism would have to re-encode as something implicit instead of an inline
comment at the exact spot it matters.

We chose not to build the registry. The investigation did surface a real bug worth fixing on its
own: three `active_nav` values ("drafts", "merch", "ranking") were dead — set by 8 call sites
across 5 route files but never checked by any template, because My Ranking/Merch moved from the
org-nav into the header's static links in an earlier refactor and nothing was ever wired up to
highlight them there. That got fixed directly (`f9dd897`) without any shared registry.

## Considered Options

- **A (chosen).** No registry. Keep the header and org-nav as inline HTML like every other static
  bit of chrome in `base.html`; fix the concrete `active_nav` bug directly.
- **B (rejected).** Build `NAV_ENTRIES` and have both `main.py` and `base.html` render from it.

## Consequences

A future architecture review may look at `main.py`'s router list and `base.html`'s nav block again
and wonder why they aren't unified. They aren't, on purpose: the real overlap is only ~4-6 items
that change rarely, and a registry wouldn't have structurally prevented the bug that actually
occurred — the bug was two links moving without anyone checking what else referenced their old nav
slot, which a registry doesn't stop either. Revisit only if the number of real nav-highlighted
destinations grows enough that manual sync becomes a genuine, repeated source of drift.
