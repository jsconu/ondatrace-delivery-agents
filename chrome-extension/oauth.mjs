/**
 * Browser-side PKCE primitives for a future Ondatrace OAuth authorization-code flow.
 * No token storage, network calls or sign-in UI lives here. Do not turn on submissions
 * until redirect URI registration and scope/resource validation are verified.
 */
const base64url = bytes => btoa(String.fromCharCode(...bytes))
  .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");

export async function createPkce(cryptoApi = crypto) {
  const verifierBytes = new Uint8Array(32);
  const stateBytes = new Uint8Array(32);
  cryptoApi.getRandomValues(verifierBytes);
  cryptoApi.getRandomValues(stateBytes);
  const verifier = base64url(verifierBytes);
  const state = base64url(stateBytes);
  const digest = await cryptoApi.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return { verifier, state, challenge: base64url(new Uint8Array(digest)) };
}

export function buildAuthorizeUrl({
  issuer, clientId, redirectUri, state, challenge, resource, scope = "read",
}) {
  const url = new URL("/authorize", issuer);
  if (url.protocol !== "https:" || !clientId || !state || !challenge || !redirectUri) {
    throw new Error("HTTPS OAuth issuer and complete PKCE parameters are required.");
  }
  // Chrome's extension identity callback is a HTTPS URL under chromiumapp.org;
  // its exact URI must be registered and validated by the authorization server.
  const redirect = new URL(redirectUri);
  if (redirect.protocol !== "https:" || !redirect.hostname.endsWith(".chromiumapp.org")) {
    throw new Error("Expected a Chrome Identity HTTPS redirect URL.");
  }
  url.searchParams.set("response_type", "code");
  url.searchParams.set("client_id", clientId);
  url.searchParams.set("redirect_uri", redirectUri);
  url.searchParams.set("scope", scope);
  url.searchParams.set("state", state);
  url.searchParams.set("code_challenge", challenge);
  url.searchParams.set("code_challenge_method", "S256");
  if (resource) url.searchParams.set("resource", resource);
  return url.toString();
}

export function parseAuthorizationCallback(callbackUrl, expectedRedirect, expectedState) {
  const actual = new URL(callbackUrl);
  const expected = new URL(expectedRedirect);
  if (actual.origin !== expected.origin || actual.pathname !== expected.pathname) {
    throw new Error("OAuth callback URL does not match the registered redirect.");
  }
  if (actual.searchParams.get("state") !== expectedState || !expectedState) {
    throw new Error("OAuth state did not match.");
  }
  if (actual.searchParams.has("error")) {
    throw new Error("OAuth authorization was not completed.");
  }
  const codes = actual.searchParams.getAll("code");
  if (codes.length !== 1 || !codes[0] || actual.hash) {
    throw new Error("OAuth callback did not contain exactly one authorization code.");
  }
  return codes[0];
}
