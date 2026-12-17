"""Operational intelligence layers: six end-to-end proofs, all local (no Docker, no network, no model calls).

  1. FastMCP per-app servers + Pydantic contracts + deterministic Code Mode run end to end with model calls disabled
  2. Docling parses a synthetic multi-column PDF locally: reading order, a structured table, exact page + box provenance
  3. The temporal graph invalidates an older fact with its time and source episode; Procedural Memory is untouched
  4. Cedar + OpenFGA deny cross-user and not-connected calls fail-closed (policy IDs logged); a WRITE pauses at the
     durable interrupt() boundary and survives a restart
  5. OpenTelemetry records parent/child spans across kernel -> Code Mode -> Cedar -> FastMCP in one trace
  6. A2A serves a valid signed Agent Card and delegates a scoped task carrying a short-lived grant, never a user token

Synthetic data (example.test), stubbed connectors, throw-away state. Run: .venv/Scripts/python eval/test_ops_intelligence.py
Set COSMO_SKIP_DOCLING=1 to skip proof 2 (Docling loads its models; the first run downloads them once).
"""

import asyncio
import dataclasses
import json
import os
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))
TMP = Path(tempfile.mkdtemp(prefix="opsintel-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "opsintel", "LOCAL_MODEL_ENDPOINT": "", "LOCAL_MODEL_ID": "",
                   "COSMO_MEMORY_MODE": "on", "MICROSOFT_ALLOWED_ACCOUNTS": "tester@example.test,other@example.test", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "GITLAB_PROJECT": "",
                   "CLOUD_BEDROCK_ENABLED": "false", "GITHUB_TOKEN": "gh-test-token", "GITHUB_REPO": "example-org/rover",
                   "GITHUB_API_URL": "http://127.0.0.1:9", "AURORA_PG_DSN": "", "COSMO_MEMORY_DSN": "", "COSMO_CHECKPOINT_DSN": "",
                   "COSMO_CHECKPOINT": "", "COSMO_KERNEL": "on", "BEDROCK_MODEL_ID": "", "COSMO_LOCAL_MODEL_HOSTS": "",
                   "COSMO_LLM": "off", "COSMO_TRACING": "on", "COSMO_TRACE_DIR": str(TMP / "traces"), "COSMO_OTLP_ENDPOINT": "",
                   "OTEL_EXPORTER_OTLP_ENDPOINT": "", "COSMO_POLICY_DB": str(TMP / "policy.db"), "OPENFGA_API_URL": "",
                   "COSMO_DURABLE": "local", "COSMO_DURABLE_DB": str(TMP / "durable.db"), "COSMO_GRAPH_URI": "",
                   "COSMO_A2A_DIR": str(TMP / "a2a"), "PUBLIC_APP_URL": "http://127.0.0.1:8010", "COSMO_MCP_TOKEN": ""})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "opsintel.db"

from backend.aios import (capabilities, codemode, contracts, gate, identity, llm_loop, mcp, observability as obs,  # noqa: E402
                          policy, router, untrusted)
from backend.aios.kernel import durable, review  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ACTOR, OID = "me", str(uuid.uuid4())
PR = identity.principal_from_claims(ACTOR, oid=OID, tenant_id=str(uuid.uuid4()), upn="tester@example.test", groups=[], profile={},
                                    extra_ids=("github:example-org/rover",))
OTHER = identity.principal_from_claims("someone-else", oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()),
                                       upn="other@example.test", groups=[], profile={})
identity.resolve_principal = lambda a, **k: PR
gate.identity.resolve_principal = lambda a, **k: PR
store.users = lambda: [{"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"], "is_primary_role": True}]
store.user = lambda uid: store.users()[0]
capabilities._microsoft = lambda a: {"access.scopes", "teams.messages", "teams.chats"}
capabilities._waypoint = lambda: set()
capabilities._gitlab = lambda: set()
capabilities._github = lambda: {"github.create_issue", "github.issue", "github.list_issues"}
capabilities._CACHE.clear()

CALLS, COMMITS = [], []


def stub(name, fn):
    def h(ctx, args):
        CALLS.append((name, dict(args)))
        return fn(args)
    gate.REGISTRY[name] = dataclasses.replace(gate.REGISTRY[name], handler=h)


stub("teams.messages", lambda a: {"messages": [{"ref": "m1", "from": "Riley Example", "where": "Rover Ops", "kind": "chat",
                                                "when": "2026-12-16T08:00:00Z", "snippet": "Wheel test moved to Friday", "web_url": ""}],
                                  "window": "last 7 days", "missing": [], "errors": []})
stub("github.list_issues", lambda a: {"issues": [{"number": 7, "title": "Wheel torque margin", "state": "open", "url": ""}],
                                      "repo": "example-org/rover"})
gate.REGISTRY["github.create_issue"] = dataclasses.replace(
    gate.REGISTRY["github.create_issue"],
    preview=lambda ctx, p: {"title": f"Create issue: {p.get('title', '')}", "target": "example-org/rover",
                            "summary": [["Title", p.get("title", "")]], "diff": f"+ title: {p.get('title', '')}"},
    commit=lambda ctx, p: (COMMITS.append(dict(p)) or {"issue": {"number": 100 + len(COMMITS)}}))

mem = obs.memory()

# ====================================================================== 1. FastMCP + contracts + Code Mode, model calls off
print("\n-- 1. deterministic core with model calls disabled")
check("1: model calls are switched off", llm_loop.llm_off())
try:
    llm_loop.guard_llm_call()
    check("1: any attempt to call a model is refused", False)
except Exception as e:
    check("1: any attempt to call a model is refused", "disabled" in str(e).lower() or "off" in str(e).lower())
base_calls = llm_loop.LLM_CALLS

servers = mcp.all_servers()
check("1: six per-app FastMCP servers", sorted(servers) == sorted(["mcp_teams", "mcp_calendar_mail", "mcp_sharepoint", "mcp_github",
                                                                   "mcp_gitlab", "mcp_waypoint"]))
listed = asyncio.run(servers["mcp_github"].list_tools())
li = next(t for t in listed if t.name == "github.list_issues")
check("1: tools publish typed input schemas", li.parameters.get("type") == "object" and "properties" in li.parameters
      and any(t.name == "github.create_issue" and "review" in (t.description or "") for t in listed))
stubs = mcp.stubs("mcp_github")
check("1: typed Code Mode SDK stubs are generated from the servers", "declare namespace" in stubs and "listIssues" in stubs)

from backend.core import auth  # noqa: E402

tok = auth.issue_token({"user_id": ACTOR, "role": "Signed-in account", "team_space": "space_all"})
from fastmcp import Client  # noqa: E402


async def mcp_call(server, tool, args, token):
    old = os.environ.get("COSMO_MCP_TOKEN", "")
    os.environ["COSMO_MCP_TOKEN"] = token
    try:
        async with Client(servers[server]) as c:
            return await c.call_tool(tool, args, raise_on_error=False)
    finally:
        os.environ["COSMO_MCP_TOKEN"] = old

n0 = len(CALLS)
res = asyncio.run(mcp_call("mcp_github", "github.list_issues", {}, tok))
data = res.structured_content or json.loads(res.content[0].text)
check("1: FastMCP call runs as the verified person through the gate", not res.is_error and data.get("status") == "ok"
      and CALLS[n0:] and CALLS[n0][0] == "github.list_issues")
res = asyncio.run(mcp_call("mcp_github", "github.list_issues", {}, ""))
check("1: FastMCP call with no session is refused (fail-closed)", res.is_error and len(CALLS) == n0 + 1)
try:
    contracts.validate_args("github.list_issues", {"state": "open", "drop_table": "x"})
    check("1: strict contracts refuse unknown arguments", False)
except Exception as e:
    check("1: strict contracts refuse unknown arguments", "drop_table" in str(e))
try:
    contracts.PlannedStep(tool="github.delete_everything", args={})
    check("1: planner output naming an unknown tool is refused", False)
except Exception:
    check("1: planner output naming an unknown tool is refused", True)
refs = contracts.correlate([contracts.Entity(kind="issue", id="7", source="github", label="Wheel torque margin EX-PWR-004"),
                            contracts.Entity(kind="message", id="m1", source="teams", label="see EX-PWR-004 before Friday")])
check("1: entity correlation is deterministic (shared IDs link items across apps)", any(len(v) == 2 for v in refs.values()))
check("1: Pydantic AI extraction is skipped with model calls off", contracts.extract(contracts.Entity, "EX-PWR-004") is None)

cm = codemode.run_script(ACTOR, PR, 'const i = await git.github.listIssues({}); return i.issues.length;', prefixes=("github.",))
check("1: Code Mode workflow runs deterministically in the sandbox", cm.status == "ok" and cm.value == 1)
r = router.handle({"user": ACTOR, "message": "@Teams what did Riley say?", "tool_scope": "all", "session_id": "ops-1"},
                  lambda x: x, lambda b, q, s: {"answer": "legacy"})
check("1: LangGraph kernel answers a Teams question end to end", "Wheel test moved to Friday" in (r.get("answer") or ""))
check("1: no model was called anywhere above", llm_loop.LLM_CALLS == base_calls)

# ====================================================================== 2. Docling
print("\n-- 2. Docling, local")
if os.getenv("COSMO_SKIP_DOCLING"):
    print("SKIP 2: COSMO_SKIP_DOCLING is set")
else:
    import pdf_fixture

    from backend.aios import docparse

    sent = []
    import socket

    real = socket.socket.connect

    def watch(self, addr):                       # any outbound connection during the parse is recorded
        sent.append(addr)
        return real(self, addr)
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    socket.socket.connect = watch
    try:
        parsed = docparse.parse(pdf_fixture.build(), "EX-THM-002 Thermal notes.pdf", data_class="restricted")
    finally:
        socket.socket.connect = real
    check("2: parsed by Docling in this process", parsed.engine == "docling" and parsed.pages == 2)
    check("2: no network connection was made while parsing (Restricted stays local)", sent == [])
    p1 = [p for p in parsed.passages if p.page == 1]
    left = next((p for p in p1 if p.text.startswith("The rover chassis")), None)
    right = next((p for p in p1 if p.text.startswith("Peak drive power")), None)
    check("2: two columns read as two separate blocks, not interleaved lines",
          left is not None and right is not None and "Peak drive" not in left.text and "battery pack between" in left.text)
    check("2: column boxes are exact (left column x<300, right column x>=300)",
          left.bbox and right.bbox and left.bbox[2] < 300 <= right.bbox[0])
    tb = parsed.tables[0] if parsed.tables else None
    check("2: the table is structured with its header and rows",
          tb is not None and tb.columns == ["Subsystem", "Mass (kg)", "Power (W)"] and ["Drive", "6.3", "160"] in tb.rows)
    check("2: the table cites page 2 with a bounding box", tb is not None and tb.page == 2 and len(tb.bbox) == 4)
    cites = docparse.passages_for_citation(parsed, "EX-THM-002 Thermal notes.pdf")
    check("2: citation passages carry page anchors", any(c["anchor"].endswith("#page=2") and c["kind"] == "table" for c in cites))

# ====================================================================== 3. temporal graph + procedural memory
print("\n-- 3. temporal knowledge graph")
from backend.aios.memory import living_memory, store as mstore, temporal_graph  # noqa: E402
from backend.aios.procedural_memory import store as pm  # noqa: E402

mstore.reset()
temporal_graph.reset()
PM_TABLES = ("pm_traces", "pm_procedures", "pm_edges", "pm_subskills", "pm_recalls", "pm_settings")


def pm_rows():
    out = []
    for t in PM_TABLES:
        try:
            out += [(t, json.dumps(r, sort_keys=True, default=str)) for r in pm.rows(f"select * from {t}")]
        except Exception as e:
            out.append((t, type(e).__name__))
    return out

pm0 = pm_rows()
owner = PR.audit_id
living_memory.upsert(owner, scope="user", kind="preference", subject_key="pref:format", statement="Prefers tables",
                     value="tables", source_turn="turn-a")
time.sleep(0.01)
living_memory.upsert(owner, scope="user", kind="preference", subject_key="pref:format", statement="Prefers bullet points",
                     value="bullet points", source_turn="turn-b")
g = temporal_graph.graph()
hist = g.facts(owner, f"user:{owner}", include_invalid=True)
fmt = [f for f in hist if f["predicate"] == "pref:format"]
old = next((f for f in fmt if f["value"] == "tables"), None)
new = next((f for f in fmt if f["value"] == "bullet points"), None)
check("3: newer fact is current, older fact is kept (not deleted)", old is not None and new is not None)
check("3: older fact is invalidated at the newer fact's valid time", old and old["invalid_at"] == new["valid_from"]
      and old["expired_at"] is not None and new["invalid_at"] is None)
check("3: each fact links to its source episode", all(f["episode_id"] and g.episode(f["episode_id"])["ref"] in ("turn-a", "turn-b")
                                                    for f in fmt))
check("3: as-of query returns what was true then", [f["value"] for f in g.as_of(owner, old["valid_from"], f"user:{owner}")
                                                   if f["predicate"] == "pref:format"] == ["tables"])
hits = g.search([owner], "format preference bullet")
check("3: hybrid retrieval returns only the current fact", hits and hits[0]["value"] == "bullet points"
      and all(h["value"] != "tables" for h in hits))
check("3: another person's facts are never returned", g.search(["someone-else"], "format preference") == [])
check("3: Procedural Memory is untouched", pm_rows() == pm0)

# ====================================================================== 4. Cedar + OpenFGA + durable pause
print("\n-- 4. policy and durable approvals")
dec = policy.authorize(PR, "github.list_issues", tier="READ", actor_id="someone-else", provenance=untrusted.MODEL)
check("4: cross-user call denied by a named Cedar policy", not dec.allowed and "cosmo.forbid.cross-user" in dec.policy_ids)
capabilities._microsoft = lambda a: set()
dec = policy.authorize(PR, "teams.messages", tier="READ", actor_id=ACTOR, provenance=untrusted.MODEL)
check("4: call without a connected credential is denied (missing-credential + no-relationship)",
      not dec.allowed and {"cosmo.forbid.missing-credential", "cosmo.forbid.no-relationship"} <= set(dec.policy_ids))
n0 = len(CALLS)
res = asyncio.run(mcp_call("mcp_teams", "teams.messages", {}, tok))
check("4: the same call through FastMCP runs nothing and says what is missing plainly",
      len(CALLS) == n0 and "Microsoft" in str(res.structured_content or res.content) and "gate" not in str(res.content).lower())
capabilities._microsoft = lambda a: {"access.scopes", "teams.messages", "teams.chats"}
dec = policy.authorize(PR, "github.create_issue", tier="WRITE", actor_id=ACTOR, provenance=untrusted.MODEL)
check("4: a change the person did not ask for is denied", not dec.allowed)
dec = policy.authorize(PR, "github.list_issues", tier="READ", actor_id=ACTOR, provenance=untrusted.MODEL)
check("4: an allowed read names the permitting policy", dec.allowed and dec.policy_ids == ["cosmo.read.signed-in-user"])
from backend.core.store import audit_entries  # noqa: E402

trail = audit_entries(limit=400)
check("4: every decision is audited with its policy ID", any("authz:" in str(e) and "cosmo.forbid.cross-user" in str(e) for e in trail))
saved = policy._load
policy._load = lambda: (_ for _ in ()).throw(RuntimeError("policy store unreadable"))
try:
    dec = policy.authorize(PR, "github.list_issues", tier="READ", actor_id=ACTOR, provenance=untrusted.MODEL)
    check("4: an evaluation error denies (fail-closed)", not dec.allowed and dec.policy_ids == ["cosmo.fail-closed"])
finally:
    policy._load = saved

n0 = len(COMMITS)
st = gate.invoke(ACTOR, "github.create_issue", {"title": "Dust seal check", "body": "after vac"}, provenance=untrusted.USER_INTENT)
aid = (st.get("approval") or {}).get("approval_id", "")
review.open_review(ACTOR, {"tool": st["tool"], "tier": st["tier"], "status": st["status"], "approval": st.get("approval")})
run = durable.get(aid)
check("4: WRITE stages and pauses at interrupt() (nothing committed)", st["status"] == "approval_required" and len(COMMITS) == n0
      and review.waiting(aid) is not None)
check("4: the pause is recorded durably with its deadline", run is not None and run.status == "waiting" and run.deadline > time.time())
review.reset()                                               # simulate a process restart
rec = durable.recover()
check("4: after a restart the pause is still there", any(x.get("run_id") == aid and x.get("waiting") for x in rec)
      and review.waiting(aid) is not None)
shown = gate.inspect(ACTOR, aid)
done = review.resume(ACTOR, aid, "approve", shown["idem_key"], shown["diff_hash"])
check("4: Inspect Diff -> Approve & Commit commits exactly once", (done or {}).get("status") == "committed" and len(COMMITS) == n0 + 1
      and durable.get(aid).status == "decided")

# ====================================================================== 5. OpenTelemetry
print("\n-- 5. tracing")
mem.clear()
cm = codemode.run_script(ACTOR, PR, 'const i = await git.github.listIssues({}); return i.issues.length;', prefixes=("github.",))
with obs.span("kernel.turn", obs.CHAIN):
    with obs.span("agent.github.act", obs.AGENT):
        codemode.run_script(ACTOR, PR, 'return (await git.github.listIssues({})).issues.length;', prefixes=("github.",))
        asyncio.run(mcp_call("mcp_github", "github.list_issues", {}, tok))
obs.flush()
spans = [obs.to_dict(s) for s in list(mem.spans)]
by_id = {s["span_id"]: s for s in spans}
turn = next(s for s in spans if s["name"] == "kernel.turn")
in_turn = [s for s in spans if s["trace_id"] == turn["trace_id"]]
names = {s["name"] for s in in_turn}


def ancestors(s):
    out = []
    while s.get("parent_id") and s["parent_id"] in by_id:
        s = by_id[s["parent_id"]]
        out.append(s["name"])
    return out

sand = next((s for s in in_turn if s["name"] == "codemode.sandbox"), None)
auth_in_sandbox = [s for s in in_turn if s["name"] == "authz.check" and "codemode.sandbox" in ancestors(s)]
mcp_span = next((s for s in in_turn if s["name"].startswith("mcp.mcp_github.")), None)
check("5: one trace holds kernel, agent, Code Mode, Cedar and FastMCP spans",
      {"kernel.turn", "agent.github.act", "codemode.sandbox", "authz.check"} <= names and mcp_span is not None)
check("5: Code Mode is a child of the agent node", sand is not None and ancestors(sand)[:2] == ["agent.github.act", "kernel.turn"])
check("5: the Cedar check is nested under the Code Mode tool call", bool(auth_in_sandbox)
      and "codemode.tool_call" in ancestors(auth_in_sandbox[0]))
check("5: the FastMCP call nests the Cedar check and the tool span", mcp_span is not None and any(
    s["name"] == "authz.check" and mcp_span["name"] in ancestors(s) for s in in_turn))
check("5: spans carry policy IDs, never raw arguments or emails", any(s["attributes"].get("authz.policy_id") for s in in_turn)
      and "example.test" not in json.dumps(in_turn))

# ====================================================================== 6. A2A
print("\n-- 6. Agent2Agent")
from backend.aios.protocol import a2a  # noqa: E402

card = a2a.card_json()
jwk = a2a.public_jwk()
check("6: Agent Card names the JSON-RPC endpoint and read-only skills", card["supportedInterfaces"][0]["url"].endswith("/a2a")
      and all("read-only" in s["tags"] for s in card["skills"]))
check("6: Agent Card signature verifies with the published key", a2a.verify_card(card, {jwk["kid"]: jwk}))
bad = dict(card, description="changed")
try:
    a2a.verify_card(bad, {jwk["kid"]: jwk})
    check("6: a tampered card is refused", False)
except Exception:
    check("6: a tampered card is refused", True)
check("6: the card carries no personal data or secrets", "example.test" not in json.dumps(card) and "token" not in json.dumps(card).lower())

SEEN = []
peer_key = {}


class Peer(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body):
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._send(PEER_CARD if self.path.endswith("agent-card.json") else {"keys": [peer_key]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append({"headers": dict(self.headers.items()), "body": body})
        self._send({"jsonrpc": "2.0", "id": body["id"], "result": {"task": {"id": "peer-1", "status": {"state": "TASK_STATE_WORKING"}}}})


srv = HTTPServer(("127.0.0.1", 0), Peer)
PEER = f"http://127.0.0.1:{srv.server_address[1]}"
threading.Thread(target=srv.serve_forever, daemon=True).start()
# the peer's own card: signed by a separate key it publishes on its own origin
saved_dir = os.environ["COSMO_A2A_DIR"]
os.environ["COSMO_A2A_DIR"] = str(TMP / "peer")
os.environ["PUBLIC_APP_URL"] = PEER
a2a._KEY.clear()
PEER_CARD = a2a.card_json()
peer_key = a2a.public_jwk()
os.environ["COSMO_A2A_DIR"] = saved_dir
os.environ["PUBLIC_APP_URL"] = "http://127.0.0.1:8010"
a2a._KEY.clear()

os.environ["COSMO_A2A_PEERS"] = ""
try:
    a2a.delegate(PR, PEER, skill="plm.lookup", text="Find part EX-1001")
    check("6: delegation to an agent not on the approved list is refused", False)
except a2a.A2AError:
    check("6: delegation to an agent not on the approved list is refused", not SEEN)
os.environ["COSMO_A2A_PEERS"] = PEER
try:
    a2a.delegate(PR, PEER, skill="plm.lookup", text="Find part EX-1001")
    check("6: delegation needs the person's own consent for that agent", False)
except a2a.A2AError:
    check("6: delegation needs the person's own consent for that agent", not SEEN)
a2a.allow_delegation(PR, PEER)
try:
    a2a.delegate(PR, PEER, skill="plm.lookup", text="Restricted: export-controlled drawing EX-1001")
    check("6: Restricted content never leaves", False)
except a2a.A2AError:
    check("6: Restricted content never leaves", not SEEN)
out = a2a.delegate(PR, PEER, skill="plm.lookup", text="Find part EX-1001 for tester@example.test",
                   data={"part": "EX-1001"}, scopes=["github.list_issues"])
sent = SEEN[-1] if SEEN else {}
grant = (sent.get("headers", {}).get("Authorization") or "")[7:]
check("6: the task is delegated and the peer's answer returned", out.get("task", {}).get("id") == "peer-1")
raw = json.dumps(sent)
check("6: no user token, Cosmo session or Microsoft/GitHub token is sent", tok not in raw and "gh-test-token" not in raw
      and grant.count(".") == 2 and "example.test" not in raw)
import jwt  # noqa: E402

claims = jwt.decode(grant, options={"verify_signature": False})
check("6: the grant is short-lived, audience-bound, scoped and pseudonymous",
      claims["aud"] == PEER and claims["exp"] - claims["iat"] <= 300 and claims["scope"] == "github.list_issues"
      and claims["sub"].startswith("anon:") and OID not in claims["sub"])
n0 = len(CALLS)
cb = a2a.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": {"parts": [
    {"data": {"tool": "github.list_issues", "args": {}}}]}}}, {"Authorization": f"Bearer {grant}"})
check("6: the peer can call back only within its scope, through the gate", cb.get("result", {}).get("task", {}).get("status", {})
      .get("state") == "TASK_STATE_COMPLETED" and CALLS[n0][0] == "github.list_issues")
cb = a2a.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "SendMessage", "params": {"message": {"parts": [
    {"data": {"tool": "github.create_issue", "args": {"title": "x"}}}]}}}, {"Authorization": f"Bearer {grant}"})
check("6: out-of-scope or write calls from a peer are refused", "error" in cb and len(CALLS) == n0 + 1)
cb = a2a.handle_jsonrpc({"jsonrpc": "2.0", "id": 3, "method": "SendMessage", "params": {}}, {"Authorization": "Bearer forged.token.x"})
check("6: a forged grant is refused", "error" in cb)
srv.shutdown()

print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} passed")
sys.exit(1 if FAIL else 0)
