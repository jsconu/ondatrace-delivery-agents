# Ondatrace Chrome extension (prototype)

Development branch for issue #119. **This is a local capture-and-review prototype, not an authenticated integration or a Chrome Web Store release.**

## Install unpacked
1. In Chrome visit `chrome://extensions`.
2. Enable Developer mode; choose **Load unpacked** and select `chrome-extension/`.
3. On an HTTPS page, highlight text, right-click and select **Review selection in Ondatrace**; alternatively open the side panel via the extension toolbar and click **Capture selected text from active tab**.
4. The side panel shows a session-only draft that can be copied or discarded.

## Security invariants
- No host permissions or blanket page access. No background page inspection.
- Evidence is captured only after explicit selection and context-menu or side-panel action. Sensitive URL paths (login, OAuth, checkout, password resets) are excluded; editable-field selections are excluded from the side-panel capture path.
- Draft data stays in `chrome.storage.session` (not persistent sync/local storage).
- URL query strings and fragments are stripped; **always review the remaining source URL**.
- No web API requests, credentials, tokens, or automatic evidence uploads.
- Content is treated as untrusted text and inserted via `.value`, never `innerHTML`.
- Restricted Chrome pages and non-HTTPS pages are not captured. Both capture paths now inspect the page's selection and reject editable fields, but browser testing across embedded frames and dynamic editors remains required before shipping.

## OAuth groundwork

The new `oauth.mjs` contains tested authorization-code PKCE helpers (random verifier/state, S256 challenge, strict Chrome Identity redirect and callback validation). It is deliberately **not connected to the UI** and does not persist tokens or request grants. The existing Ondatrace MCP OAuth provider advertises `/authorize`, `/token` and `/register`, but its actual compatibility with the Chrome Identity callback and extension-origin network requests needs integration tests before login can be enabled. The extension must use a dedicated client registration bound to `chrome.identity.getRedirectURL()`, require a short-lived per-person/per-org read grant, and never use the web app session cookie as a credential.\n\n## Blockers before enabling submission
- Auth: implement a dedicated extension-safe OAuth/OIDC PKCE flow with short-lived credentials, tenant/user binding and logout. Existing cookie-only website sessions must not be assumed to authenticate the extension.
- Server: the current `stage_host_evidence` contract is for Claude/ChatGPT and explicitly does **not** persist submitted browser evidence. Implement a browser-specific endpoint with explicit consent, project membership, retention, audience, source-URL sanitization, audit logging and idempotency.
- UI: real project picker from authorized projects; archived/paused/completed project safeguards; confirmation and evidence history; Today queue integration.
- Tests: browser integration tests, access control, token expiry, URL sanitization, sensitive-page exclusions, Chrome Web Store review.
- Store/privacy review: permission justification, privacy policy, opt-in behavior and enterprise data-handling guidance.

Do not configure submission to use the existing `add_signal` as a workaround: that would bypass the privacy requirements established in `src/pmo_agents/host_evidence.py`.

## Developer tests

Run `node --test chrome-extension/tests/*.test.cjs` (Node.js 22). The tests now execute the actual context-menu injected selection function against editable/noneditable DOM fixtures and exercise PKCE helper validation. A dedicated GitHub Actions workflow validates the manifest and service-worker capture guards. These lightweight unit tests do **not** replace real Chrome extension end-to-end testing or an application security review.
