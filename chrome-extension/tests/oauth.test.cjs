const test = require("node:test");
const assert = require("node:assert/strict");
const { webcrypto } = require("node:crypto");

const importOauth = () => import("../oauth.mjs");
const REDIRECT = "https://abcdefghijklmnop.chromiumapp.org/ondatrace";

test("PKCE creates unique challenge/verifier/state", async () => {
  const { createPkce } = await importOauth();
  const a = await createPkce(webcrypto), b = await createPkce(webcrypto);
  assert.match(a.verifier, /^[A-Za-z0-9_-]{43}$/);
  assert.match(a.state, /^[A-Za-z0-9_-]{43}$/);
  assert.match(a.challenge, /^[A-Za-z0-9_-]{43}$/);
  assert.notEqual(a.state, b.state);
  assert.notEqual(a.verifier, b.verifier);
});

test("authorize URL includes OAuth code + S256 challenge and correct redirect", async () => {
  const { buildAuthorizeUrl } = await importOauth();
  const url = new URL(buildAuthorizeUrl({
    issuer: "https://ondatrace.example",
    clientId: "chrome-test",
    redirectUri: REDIRECT,
    state: "some-state",
    challenge: "some-challenge",
    resource: "https://ondatrace.example/mcp",
  }));
  assert.equal(url.pathname, "/authorize");
  assert.equal(url.searchParams.get("response_type"), "code");
  assert.equal(url.searchParams.get("code_challenge_method"), "S256");
  assert.equal(url.searchParams.get("scope"), "read");
  assert.equal(url.searchParams.get("redirect_uri"), REDIRECT);
});

test("unsafe issuer or non-Chrome redirect is rejected", async () => {
  const { buildAuthorizeUrl } = await importOauth();
  const args = {
    issuer: "https://ondatrace.example", clientId: "id",
    redirectUri: REDIRECT, state: "state", challenge: "challenge",
  };
  assert.throws(() => buildAuthorizeUrl({...args, issuer: "http://ondatrace.example"}));
  assert.throws(() => buildAuthorizeUrl({...args, redirectUri: "https://attacker.example/callback"}));
});

test("callback checks state, exact callback address and code cardinality", async () => {
  const { parseAuthorizationCallback } = await importOauth();
  const url = REDIRECT + "?code=approved&state=xyz";
  assert.equal(parseAuthorizationCallback(url, REDIRECT, "xyz"), "approved");
  assert.throws(() => parseAuthorizationCallback(url, REDIRECT, "other"));
  assert.throws(() => parseAuthorizationCallback("https://attacker.example/?code=approved&state=xyz", REDIRECT, "xyz"));
  assert.throws(() => parseAuthorizationCallback(REDIRECT+"?code=a&code=b&state=xyz", REDIRECT, "xyz"));
  assert.throws(() => parseAuthorizationCallback(REDIRECT+"?error=access_denied&state=xyz", REDIRECT, "xyz"));
  assert.throws(() => parseAuthorizationCallback(url+"#unexpected", REDIRECT, "xyz"));
});
