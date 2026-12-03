# Org access checks are plain functions, not FastAPI dependencies

`require_org_access` bundled membership, the two area-access toggles, the Billing Gate, and Header
Skyline computation behind one seam. We split the Billing Gate and Header Skyline out to
`webapp/org_access.py`, but kept them as plain, directly-callable functions rather than making them
their own `Depends()`-decorated FastAPI dependencies, even though `require_org_owner` already
chains through `require_org_access` that exact way. We checked: no route wants a subset of these
concerns — every org-scoped route, including the billing pages themselves, needs all of them
together — so a second public seam would have had no real second adapter behind it, just more
places to write `Depends(...)` for the same bundle every caller already wants.

## Considered Options

- **A (chosen).** Plain functions, called directly inside `require_org_access`. Every route's
  `Depends(require_org_access)` is unchanged.
- **B (rejected).** Real `Depends()`-decorated dependencies, chained the way `require_org_owner`
  chains through `require_org_access`. Would have meant updating every org-scoped route's own
  signature for no caller-side benefit.

## Consequences

A future contributor may look at `check_billing_gate`/`compute_header_context` next to
`require_org_owner`'s own `Depends()` chain and assume the inconsistency is an oversight. It isn't
— revisit Option B only if a real route ever needs one of these concerns without the others.
