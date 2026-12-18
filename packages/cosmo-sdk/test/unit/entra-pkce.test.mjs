// The direct Entra PKCE flow against a local HTTP token endpoint that verifies the code_verifier like Entra does.
import { test } from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { createHash } from "node:crypto";
import { CosmoAuth, CosmoAuthError, memoryStore } from "../../dist/index.js";

function entra() {
  const codes = new Map();
  let refreshes = 0;
  const srv = http.createServer((req, res) => {
    let body = "";
    req.on("data", (d) => (body += d)).on("end", () => {
      const f = new URLSearchParams(body);
      const json = (status, o) => (res.writeHead(status, { "Content-Type": "application/json" }), res.end(JSON.stringify(o)));
      if (req.url !== "/tenant-x/oauth2/v2.0/token") return json(404, {});
      if (f.get("grant_type") === "authorization_code") {
        const c = codes.get(f.get("code"));
        codes.delete(f.get("code"));
        const s256 = createHash("sha256").update(f.get("code_verifier") ?? "").digest("base64url");
        if (!c || c.challenge !== s256 || c.redirect !== f.get("redirect_uri")) return json(400, { error: "invalid_grant", error_description: "AADSTS501481: The code verifier does not match." });
        return json(200, { access_token: "at-1", refresh_token: "rt-1", expires_in: 3600 });
      }
      if (f.get("grant_type") === "refresh_token" && f.get("refresh_token") === "rt-1") {
        refreshes++;
        return json(200, { access_token: `at-r${refreshes}`, expires_in: 3600 });
      }
      json(400, { error: "invalid_grant" });
    });
  });
  return { srv, codes, refreshes: () => refreshes };
}

test("begin -> Entra redirect -> complete exchanges the code with the matching verifier; refresh is single-flight", async () => {
  const e = entra();
  await new Promise((r) => e.srv.listen(0, "127.0.0.1", r));
  const authority = `http://127.0.0.1:${e.srv.address().port}/tenant-x`;
  const cfg = { tenantId: "tenant-x", clientId: "client-x", redirectUri: "http://localhost:1420/auth/callback", scopes: ["api://cosmo/access_as_user"], authority };
  const auth = new CosmoAuth({ baseUrl: "http://127.0.0.1:9", entra: cfg, store: memoryStore() });

  const { url, state } = await auth.beginEntraSignIn({ prompt: "select_account" });
  const u = new URL(url);
  assert.equal(u.pathname, "/tenant-x/oauth2/v2.0/authorize");
  assert.equal(u.searchParams.get("code_challenge_method"), "S256");
  assert.equal(u.searchParams.get("scope"), "openid profile offline_access api://cosmo/access_as_user");
  assert.equal(u.searchParams.get("state"), state);
  e.codes.set("code-1", { challenge: u.searchParams.get("code_challenge"), redirect: cfg.redirectUri });

  await assert.rejects(auth.completeEntraSignIn(`${cfg.redirectUri}?code=code-1&state=forged`), CosmoAuthError, "unknown state refused");
  const s = await auth.completeEntraSignIn(`${cfg.redirectUri}?code=code-1&state=${state}`);
  assert.equal(s.kind, "entra");
  assert.equal(await auth.getToken(), "at-1");
  await assert.rejects(auth.completeEntraSignIn(`${cfg.redirectUri}?code=code-1&state=${state}`), CosmoAuthError, "state is one-time");

  // near expiry: concurrent callers share one refresh
  const cur = await auth.session();
  await auth["save"]({ ...cur, expiresAt: Math.floor(Date.now() / 1000) + 10 });
  const toks = await Promise.all([auth.getToken(), auth.getToken(), auth.getToken()]);
  assert.deepEqual(toks, ["at-r1", "at-r1", "at-r1"]);
  assert.equal(e.refreshes(), 1);
  assert.equal((await auth.session()).refreshToken, "rt-1", "refresh token kept when Entra does not rotate it");
  e.srv.close();
});

test("an Entra error redirect is reported in words, and a bad verifier is refused", async () => {
  const e = entra();
  await new Promise((r) => e.srv.listen(0, "127.0.0.1", r));
  const authority = `http://127.0.0.1:${e.srv.address().port}/tenant-x`;
  const cfg = { tenantId: "tenant-x", clientId: "c", redirectUri: "http://localhost:1420/cb", scopes: [], authority };
  const auth = new CosmoAuth({ baseUrl: "http://127.0.0.1:9", entra: cfg });
  await assert.rejects(auth.completeEntraSignIn(`${cfg.redirectUri}?error=access_denied&error_description=The+user+cancelled`), /The user cancelled/);
  const { state } = await auth.beginEntraSignIn();
  e.codes.set("code-2", { challenge: "not-the-challenge", redirect: cfg.redirectUri });
  await assert.rejects(auth.completeEntraSignIn(`${cfg.redirectUri}?code=code-2&state=${state}`), /code verifier does not match/);
  assert.equal(await auth.getToken(), null);
  e.srv.close();
});
