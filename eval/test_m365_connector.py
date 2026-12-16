"""Microsoft 365 connector tests: delegated PKCE sign-in, allow-list, session binding, scope skips,
read-only Graph allow-list, token handling and the source-viewer/digital-thread payload.

The token endpoint and the Graph transport are replaced with in-memory fakes, so this runs offline
in GitHub Actions. It resets `state/`, so outside CI it requires --reset-ok.

    python eval/test_m365_connector.py --reset-ok
"""

import base64
import io
import json
import os
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if not os.environ.get("CI") and "--reset-ok" not in sys.argv:
    sys.exit("Refusing to run: this test resets state/. Run in CI or pass --reset-ok.")

TENANT = "11111111-2222-3333-4444-555555555555"
CLIENT = "66666666-7777-8888-9999-000000000000"
ALLOWED = "owner@example.test"
os.environ.update({
    "MICROSOFT_TENANT_ID": TENANT, "MICROSOFT_CLIENT_ID": CLIENT, "MICROSOFT_CLIENT_SECRET": "test-client-secret",
    "MICROSOFT_REDIRECT_URI": "http://localhost:3000/api/auth/callback", "FRONTEND_URL": "http://localhost:3000",
    "MICROSOFT_ALLOWED_ACCOUNTS": "",
    "MICROSOFT_LOGIN_SCOPES": "", "SESSION_SECRET": "test-session-secret",
    "GITHUB_TOKEN": "", "GITHUB_REPO": "", "GITHUB_REPOSITORY": "", "DEV_MOCK_AUTH": "true",
})

from backend.connectors import m365_client, ms_oauth  # noqa: E402
from backend.core import auth, document_inspector, store  # noqa: E402

ACCESS = "fake-access-token-value"
REQUESTS: list[dict] = []
ROUTES: dict[tuple[str, str], object] = {}


def jwt(claims: dict) -> str:
    seg = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"e30.{seg}.sig"


def id_claims(real_nonce: str, **over) -> dict:
    return {"aud": CLIENT, "tid": TENANT, "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0", "nonce": real_nonce,
            "exp": 9999999999, "oid": "aaaaaaaa-0000-0000-0000-000000000001", "preferred_username": ALLOWED, **over}


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    def open(self, req, timeout=None):
        url = req.full_url
        REQUESTS.append({"url": url, "method": req.get_method(), "auth": req.get_header("Authorization")})
        path = url.replace(ms_oauth.GRAPH, "").split("?")[0]
        for (method, prefix), payload in ROUTES.items():
            if req.get_method() == method and (path == prefix or url == prefix):
                return FakeResp(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
        raise AssertionError(f"unexpected request {req.get_method()} {url}")


ms_oauth._opener = lambda: FakeOpener()
TOKEN_RESPONSES: list[dict] = []
ms_oauth._token_request = lambda form: TOKEN_RESPONSES.pop(0)


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def start_login() -> tuple[str, str]:
    url = ms_oauth.build_login_redirect()
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
    check(f"/{TENANT}/oauth2/v2.0/authorize" in url, "authority must be the configured tenant, not /common")
    check(q["code_challenge_method"] == "S256" and len(q["code_challenge"]) >= 43, "PKCE S256 challenge missing")
    check("https://graph.microsoft.com/.default" in q["scope"] and "offline_access" in q["scope"], "default scopes wrong")
    return q["state"], q["nonce"]


def sign_in(scopes: str, **claim_over) -> str:
    state, nonce = start_login()
    TOKEN_RESPONSES.append({"access_token": ACCESS, "refresh_token": "fake-refresh", "expires_in": 3600, "scope": scopes,
                            "id_token": jwt(id_claims(nonce, **claim_over))})
    return ms_oauth.handle_callback({"state": state, "code": "auth-code"})


def main() -> None:
    store.reset()

    # 1. Fail-closed defaults: no allow-list -> no sign-in; password login off.
    try:
        ms_oauth.build_login_redirect()
        raise AssertionError("empty allow-list must block sign-in")
    except PermissionError:
        pass
    check(not hasattr(auth, "login") and not hasattr(auth, "update_profile"), "no static password login may exist")
    store.ensure_initialized()
    roles = auth.public_role_directory()
    check(roles and all(r["email"] == "" for r in roles), "roles must carry no demo email addresses")
    with store.get_db() as conn:
        creds = conn.execute("select count(*) c from auth_users where password_hash != '' or salt != '' or email like '%@%'").fetchone()["c"]
    check(creds == 0, "auth_users must hold no credentials or addresses")
    pub = ms_oauth.status()
    check("tenant" not in json.dumps(pub).lower() and "password" not in json.dumps(pub).lower(), "public status leaks config")

    os.environ["MICROSOFT_ALLOWED_ACCOUNTS"] = f"{ALLOWED}, someone-else-oid"

    # 2. Denials: other account, other tenant, nonce mismatch. Ledger holds a fingerprint, not the email.
    for over, label in (({"preferred_username": "intruder@example.test", "oid": "x"}, "account"),
                        ({"tid": "99999999-0000-0000-0000-000000000000"}, "tenant"),
                        ({"nonce": "wrong"}, "nonce")):
        redirect = sign_in("User.Read", **over)
        check("ms_error=" in redirect and "ms_code=" not in redirect, f"{label} check did not deny")
    ledger = json.dumps(store.audit_entries(50))
    check("intruder@example.test" not in ledger and "acct-" in ledger, "audit ledger must not contain account emails")

    # 3. Allowed account -> one-time code -> Cosmo token with msid; no Graph token anywhere in the response.
    redirect = sign_in("openid profile email offline_access User.Read Files.Read.All Sites.Read.All Team.ReadBasic.All Channel.ReadBasic.All")
    check("ms_code=" in redirect, "allowed account should sign in")
    code = urllib.parse.parse_qs(urllib.parse.urlparse(redirect).query)["ms_code"][0]
    res = ms_oauth.exchange_one_time_code(code)
    dumped = json.dumps(res)
    check(ACCESS not in dumped and "fake-refresh" not in dumped, "Graph tokens must never reach the client")
    ME = store.primary_role_id()
    check(res["user"]["user_id"] == ME, "an allowed account signs in as itself (no Cosmo roles)")
    check(res["user"]["email"] == ALLOWED, "the session shows the signed-in Microsoft account itself")
    check(ALLOWED not in json.dumps(store.audit_entries(80)) + json.dumps(store.load("events", [])), "account email must stay out of audit/events")
    check(ALLOWED not in json.dumps(store.load("ms_sessions_v2", {})), "account email must not be stored in plaintext")
    claims = auth.verify_token(res["token"])
    check(claims and claims.get("msid"), "Cosmo token must carry the msid binding")
    try:
        ms_oauth.exchange_one_time_code(code)
        raise AssertionError("one-time code must not be reusable")
    except PermissionError:
        pass

    # 3b. Entra app-role claims don't create Cosmo roles: permissions come from the tools.
    redirect_r = sign_in("User.Read", roles=["Executive.CEO"])
    other = ms_oauth.exchange_one_time_code(urllib.parse.parse_qs(urllib.parse.urlparse(redirect_r).query)["ms_code"][0])
    check(other["user"]["user_id"] == ME, "app-role claims must not change who you are in Cosmo")

    # 4. Tokens at rest: sealed or not persisted at all; legacy plaintext key wiped.
    stored = json.dumps(store.load("ms_sessions_v2", {}))
    check(ACCESS not in stored and "fake-refresh" not in stored, "tokens must not be stored in plaintext")
    check(not store.load("ms_sessions", {}), "legacy plaintext session store must be empty")

    # 5. Binding: no bound session -> not connected; bound session used by another role -> denied.
    check(m365_client.overview(ME)["connected"] is False, "unbound request must not see Microsoft data")
    bound = ms_oauth.bind_request({"Authorization": f"Bearer {res['token']}"})
    try:
        try:
            m365_client.list_teams("someone-else")
            raise AssertionError("a Microsoft session must not be usable by another identity")
        except PermissionError:
            pass

        # 6. Read-only Graph allow-list: chat writes, other users' data and other writes are refused before any request.
        #    (The person's own chat list and chat messages are readable with GET only, for "who messaged/mentioned me".)
        before = len(REQUESTS)
        for method, path in (("POST", "/chats/abc/messages"), ("GET", "/chats/abc/members"), ("GET", "/users/someone/chats"),
                             ("GET", "/users/someone/drive"),
                             ("GET", "/me/messages"), ("POST", "/teams/t/channels/c/messages"), ("GET", "https://evil.example/x")):
            try:
                ms_oauth.graph(ME, method, path, {} if method == "POST" else None)
                raise AssertionError(f"{method} {path} must be blocked")
            except PermissionError:
                pass
        check(len(REQUESTS) == before, "blocked paths must not reach the network")
        for bad in ("../users", "a/b", ""):
            try:
                ms_oauth.graph_id(bad)
                raise AssertionError(f"id {bad!r} must be rejected")
            except ValueError:
                pass

        # 7. Missing scopes skip cleanly (no ChannelMessage.Read.All / Calendars.Read on this token).
        ROUTES[("GET", "/me/joinedTeams")] = {"value": [{"id": "team-1", "displayName": "Engineering"}]}
        ROUTES[("GET", "/teams/team-1/channels")] = {"value": [{"id": "19:chan@thread.tacv2", "displayName": "General", "membershipType": "standard"}]}
        ROUTES[("GET", "/sites")] = {"value": [{"id": "host,site-guid,web-guid", "displayName": "Programs", "webUrl": "https://x/sites/p"}]}
        ROUTES[("GET", "/me/drive/recent")] = {"value": []}
        ov = m365_client.overview(ME)
        check(ov["connected"] and ov["events"]["skipped"] and not ov["events"]["error"], "calendar must be skipped, not fail")
        check(ov["sites"]["items"][0]["id"] == "host,site-guid,web-guid", "sites must come from Graph")
        skipped = m365_client.api_get(ME, "/api/m365/channel/messages", {"team_id": "team-1", "channel_id": "19:chan@thread.tacv2"})
        check(skipped.get("skipped"), "channel messages must be skipped without ChannelMessage.Read.All")

        # 8. Download: pre-authenticated downloadUrl is fetched WITHOUT the bearer token.
        ROUTES[("GET", "/drives/drive-1/items/item-1")] = {
            "id": "item-1", "name": "Interface notes.txt", "size": 64, "file": {"mimeType": "text/plain"},
            "parentReference": {"driveId": "drive-1"}, "webUrl": "https://x/sites/p/notes.txt",
            "@microsoft.graph.downloadUrl": "https://tenant.sharepoint.example/download?tempauth=abc"}
        ROUTES[("GET", "https://tenant.sharepoint.example/download?tempauth=abc")] = b"Mass budget per REQ-101 is 1800 g.\nThermal margin ok."
        ROUTES[("POST", "/drives/drive-1/items/item-1/preview")] = {"getUrl": "https://x/embed/preview"}
        passages = m365_client.item_text(ME, "drive-1", "item-1")
        dl = [r for r in REQUESTS if r["url"].startswith("https://tenant.sharepoint.example")]
        check(dl and all(r["auth"] is None for r in dl), "Graph token must not be sent to the download URL")
        check(any("REQ-101" in p["text"] for p in passages), "file text must be read")
        graph_calls = [r for r in REQUESTS if r["url"].startswith(ms_oauth.GRAPH)]
        check(all(r["auth"] == f"Bearer {ACCESS}" for r in graph_calls), "Graph calls use the delegated token")

        # 9. Source viewer + digital thread.
        view = document_inspector.inspect_source(ME, "m365:drive-1:item-1")
        check(view["allowed"] and view["kind"] == "m365_file" and view["preview"]["embed_url"], "inspector payload incomplete")
        check("REQ-101" in view["thread_ids"] and "downloadUrl" not in json.dumps(view), "thread ids / no download URL leak")

        # 10. Chat answer: search -> open -> check passages; cites are stable drive/item ids.
        ROUTES[("POST", "/search/query")] = {"value": [{"hitsContainers": [{"hits": [{"summary": "mass <b>budget</b>", "resource": {
            "id": "item-1", "name": "Interface notes.txt", "parentReference": {"driveId": "drive-1"}, "lastModifiedDateTime": "2026-12-01T00:00:00Z"}}]}]}]}
        ans = m365_client.live_answer(ME, "mass budget", "m365")
        check(ans["sources"] == ["m365:drive-1:item-1"] and "1 matching passage" in ans["answer"], "checked-document answer wrong")
        check(not any("/chats" in r["url"] for r in REQUESTS), "a document answer must not touch /chats")

        # 11. Sign-out removes the session.
        from backend.core import auth_policy

        hdrs = {"Authorization": f"Bearer {res['token']}"}
        check(auth_policy.resolve_actor_from_request(hdrs) == ME, "live session token must authenticate")
        ms_oauth.sign_out_current()
        check(m365_client.overview(ME)["connected"] is False, "sign-out must end the Microsoft session")

        # 12. One sign-in for the whole app: once the Microsoft session ends, the app token is rejected
        #     everywhere (the UI returns to the login page) instead of each tool asking to sign in.
        check(not ms_oauth.session_alive(claims["msid"]), "ended session must not be alive")
        try:
            auth_policy.resolve_actor_from_request(hdrs)
            raise AssertionError("token of an ended Microsoft session must be rejected")
        except ms_oauth.MicrosoftNotConnected:
            pass
    finally:
        ms_oauth.unbind(bound)
    print("Microsoft 365 connector tests: all passed")


if __name__ == "__main__":
    main()
