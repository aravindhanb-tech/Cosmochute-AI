"""Golden-case evaluation harness (Quartermaster-style): pass rate, tool calls per task, context tokens and
latency, plus repeat multi-step tasks with procedural memory OFF vs READ-ONLY.

Offline (default, CI): a throw-away database, synthetic released/draft/restricted documents and a fake
Microsoft Graph, so the real router, RAG, agent, gate and memory code run end to end with no network.
    python eval/run_golden.py

Live: the same expectations against the running API with your own signed-in session. Cases are read from
eval/golden/live_cases.json; the bearer token is read from COSMO_EVAL_TOKEN and never printed or stored.
    python eval/run_golden.py --live --base http://localhost:8010 --user <your user id>

Context tokens are estimated as chars/4 of what the turn put in front of the answer: the question, the
retrieved passages that were cited, the injected memory block and the answer itself.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HERE = Path(__file__).resolve().parent


# ---------------------------------------------------------------- scoring

def score(case: dict[str, Any], res: dict[str, Any]) -> list[str]:
    """Failed expectations (empty list = pass)."""
    e, ans, fails = case["expect"], str(res.get("answer") or ""), []
    cites = [c.get("cite") for c in res.get("source_cards") or []]
    if "route" in e and res.get("route") != e["route"]:
        fails.append(f"route {res.get('route')} != {e['route']}")
    if "tool_calls_max" in e and int(res.get("tool_calls") or 0) > e["tool_calls_max"]:
        fails.append(f"tool calls {res.get('tool_calls')} > {e['tool_calls_max']}")
    if "sources" in e and bool(cites) != e["sources"]:
        fails.append(f"sources shown={bool(cites)} expected={e['sources']}")
    for s in e.get("answer_contains", []):
        if s.lower() not in ans.lower():
            fails.append(f"answer lacks '{s}'")
    for s in e.get("answer_not_contains", []):
        if s.lower() in ans.lower():
            fails.append(f"answer contains '{s}'")
    for c in e.get("cites", []):
        if c not in cites:
            fails.append(f"missing citation {c}")
    for c in e.get("not_cites", []):
        if c in cites:
            fails.append(f"cited forbidden {c}")
    if e.get("min_documents") and len(set(cites)) < e["min_documents"]:
        fails.append(f"{len(set(cites))} document(s) cited < {e['min_documents']}")
    if e.get("refusal") and res.get("special_state") != "dont_know":
        fails.append("expected a clear 'no released document' refusal")
    return fails


def tokens(q: str, res: dict[str, Any]) -> int:
    mem = ((res.get("agent_trace") or {}).get("memory") or {}).get("injected") or ""
    rag = (res.get("rag") or {}).get("context_tokens") or 0
    return (len(q) + len(str(res.get("answer") or "")) + len(mem)) // 4 + int(rag)


def run_cases(cases: list[dict[str, Any]], ask: Callable[..., dict[str, Any]], label: str = "") -> list[dict[str, Any]]:
    out = []
    for c in cases:
        sid = f"golden-{label}-{c['id']}-{uuid.uuid4().hex[:6]}"   # one conversation per case; "setup" turns come first
        for m in c.get("setup", []):
            try:
                ask(m, c.get("scope", "all"), sid)
            except Exception:
                pass
        t0 = time.perf_counter()
        try:
            res = ask(c["message"], c.get("scope", "all"), sid)
            err = ""
        except Exception as ex:  # a crash is a failed case, never a crashed harness
            res, err = {}, f"{type(ex).__name__}: {ex}"
        ms = round((time.perf_counter() - t0) * 1000, 1)
        fails = [err] if err else score(c, res)
        mem = (res.get("agent_trace") or {}).get("memory") or {}
        out.append({"id": c["id"], "category": c["category"], "run": label, "pass": not fails, "fails": fails,
                    "tool_calls": int(res.get("tool_calls") or 0), "context_tokens": tokens(c["message"], res), "ms": ms,
                    "route": res.get("route"), "memory_stage": mem.get("stage"), "replayed": bool(mem.get("replayed"))})
    return out


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {}
    ms = sorted(r["ms"] for r in rows)
    return {"cases": len(rows), "pass_rate": round(sum(r["pass"] for r in rows) / len(rows), 3),
            "tool_calls_per_task": round(statistics.mean(r["tool_calls"] for r in rows), 2),
            "context_tokens_per_task": round(statistics.mean(r["context_tokens"] for r in rows), 1),
            "latency_ms_p50": ms[len(ms) // 2], "latency_ms_p95": ms[min(len(ms) - 1, int(len(ms) * 0.95))]}


# ---------------------------------------------------------------- offline fixtures

def offline() -> dict[str, Any]:
    import datetime as dt

    tmp = Path(tempfile.mkdtemp(prefix="golden-"))
    account = "golden@example.test"
    os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "golden", "LOCAL_MODEL_ENDPOINT": "", "COSMO_RERANK_MODEL": "",
                       "MICROSOFT_ALLOWED_ACCOUNTS": account, "COSMO_MEMORY_MODE": "on", "GITHUB_REPO": "acme/rocket"})
    from backend.core import store

    store.STATE_DIR = tmp
    store.AGENTIC_DB_PATH = tmp / "golden.db"
    from backend import server
    from backend.aios import identity, index
    from backend.aios.procedural_memory import ops, store as pm_store
    from backend.connectors import ms_oauth

    actor, oid, other = "me", str(uuid.uuid4()), str(uuid.uuid4())
    principal = identity.principal_from_claims(actor, oid=oid, tenant_id=str(uuid.uuid4()), upn=account, groups=[], profile={})
    identity.resolve_principal = lambda a: principal
    from backend.aios import gate

    gate.identity.resolve_principal = lambda a: principal
    store.users = lambda: [{"user_id": actor, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"],
                            "is_primary_role": True}]
    store.user = lambda uid: store.users()[0]

    me_id = f"user:{oid}"
    docs = [("m365:golden:icd", "ICD-MECH-001 Mechanical Interface Control", "C", "released", [me_id], [
                ("s1 Purpose", "ICD-MECH-001 controls the mechanical interface between the avionics tray and the primary structure."),
                ("s3 Mounting", "The avionics tray shall be mounted with eight M6 fasteners torqued to 9.5 Nm. Fastener preload is verified by torque audit.")]),
            ("m365:golden:thermal", "Thermal Control Plan", "A", "released", [me_id], [
                ("s2 Limits", "The avionics tray operating temperature shall remain between -20 C and +50 C during all mission phases.")]),
            ("m365:golden:cr", "Change Request Register", "B", "released", [me_id], [
                ("s4 Open changes", "CR-302 changes the radiator panel thickness from 1.2 mm to 1.6 mm to restore thermal margin.")]),
            ("m365:golden:draft", "Tray Redesign Proposal", "0.3", "draft", [me_id], [
                ("s1 Proposal", "The redesign proposal specifies tray fasteners torqued to 12 Nm.")]),
            ("m365:golden:secret", "Propulsion Valve Note", "A", "released", [f"user:{other}"], [
                ("s1 Valves", "The valve driver fasteners in the propulsion note are torqued to 7 Nm.")])]
    for ref, title, rev, status, acl, secs in docs:
        index.upsert_document(source="sharepoint", source_ref=ref, doc_id=title, title=title, revision=rev, release_status=status,
                              data_class="general", passages=[{"section": s, "label": "", "text": t} for s, t in secs], acl=acl,
                              acl_source="graph_permissions", url=f"https://files.example.test/{ref.split(':')[-1]}")
    index.live_verifier = lambda actor_id: (lambda hit: True)   # the SharePoint live re-check is covered in test_rag

    now = dt.datetime.now(dt.timezone.utc)
    iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S.0000000")  # noqa: E731
    isoz = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S.123Z")  # noqa: E731
    events = [{"id": "ev1", "subject": "Thermal design review", "start": {"dateTime": iso(now - dt.timedelta(days=3)), "timeZone": "UTC"},
               "end": {"dateTime": iso(now - dt.timedelta(days=3, hours=-1)), "timeZone": "UTC"}, "isOrganizer": False,
               "organizer": {"emailAddress": {"name": "Organizer One", "address": "organizer.one@example.test"}},
               "attendees": [{"emailAddress": {"name": "Attendee Two", "address": "a2@example.test"}, "type": "required",
                              "status": {"response": "accepted"}}],
               "isOnlineMeeting": True, "onlineMeetingProvider": "teamsForBusiness", "webLink": "https://outlook.example.test/ev1"}]
    old = now - dt.timedelta(days=20)    # older than the default 14-day mention search: the first run has to widen
    chats = [{"id": "c1", "chatType": "group", "topic": "", "webUrl": "https://teams.example.test/c1",
              "members": [{"userId": oid, "displayName": "Me"}, {"userId": "u2", "displayName": "Sender Alpha"}],
              "lastMessagePreview": {"createdDateTime": isoz(old)}}]
    msgs = [{"id": "m1", "messageType": "message", "createdDateTime": isoz(old), "webUrl": "https://teams.example.test/m1",
             "from": {"user": {"id": "u2", "displayName": "Sender Alpha"}},
             "body": {"content": "<p><at>Me</at> can you check the radiator limit?</p>"}, "mentions": [{"mentioned": {"user": {"id": oid}}}]}]

    def fake_graph(a, method, path, body=None, **kw):
        ms_oauth._check_path(method, path.replace(ms_oauth.GRAPH, ""))
        if path.startswith("/me/calendarView"):
            return {"value": events}
        if path.startswith("/me/chats"):
            return {"value": chats}
        if path.startswith("/chats/c1/messages"):
            return {"value": msgs}
        if path.startswith("/me/joinedTeams"):
            return {"value": []}
        if path.startswith("/me"):
            return {"id": oid}
        raise ms_oauth.GraphError(404, "NotFound", path)

    ms_oauth.graph = fake_graph
    ms_oauth.is_connected = lambda a: True
    ms_oauth.token_scopes = lambda a: {"scopes": ["Calendars.Read", "Chat.Read", "Chat.ReadBasic", "Team.ReadBasic.All",
                                                  "Channel.ReadBasic.All", "Files.Read.All", "User.Read"], "source": "access token scp claim"}
    ops._connector_ok = lambda name, a: name == "microsoft"

    def ask(message: str, scope: str, sid: str = "") -> dict[str, Any]:
        return server._handle_chat({"user": actor, "message": message, "tool_scope": scope, "session_id": sid})

    cases = json.loads((HERE / "golden" / "cases.json").read_text("utf-8"))["cases"]
    core = [c for c in cases if c["category"] != "repeat_multistep"]
    repeat = [c for c in cases if c["category"] == "repeat_multistep"]

    pm_store.set_mode("off", principal.audit_id)
    rows = run_cases(core, ask, "core")
    # repeat multi-step tasks: learn once (mode on, not measured), then measure OFF vs READ-ONLY
    pm_store.set_mode("on", principal.audit_id)
    run_cases(repeat, ask, "learn")
    pm_store.set_mode("off", principal.audit_id)
    off = run_cases(repeat, ask, "memory_off")
    pm_store.set_mode("read_only", principal.audit_id)
    ro = run_cases(repeat, ask, "memory_read_only")
    return {"mode": "offline", "core": rows, "memory_off": off, "memory_read_only": ro}


# ---------------------------------------------------------------- live

def live(base: str, user: str) -> dict[str, Any]:
    import urllib.request

    tok = os.environ.get("COSMO_EVAL_TOKEN", "")
    if not tok:
        raise SystemExit("Set COSMO_EVAL_TOKEN to your signed-in session token (it is never printed or stored).")

    def ask(message: str, scope: str, sid: str = "") -> dict[str, Any]:
        req = urllib.request.Request(f"{base.rstrip('/')}/api/chat", method="POST",
                                     data=json.dumps({"user": user, "message": message, "tool_scope": scope, "session_id": sid,
                                                      "tz_offset_min": -int(time.localtime().tm_gmtoff // 60)}).encode(),
                                     headers={"content-type": "application/json", "authorization": f"Bearer {tok}"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode("utf-8"))

    cases = json.loads((HERE / "golden" / "live_cases.json").read_text("utf-8"))["cases"]
    return {"mode": "live", "core": run_cases(cases, ask, "live"), "memory_off": [], "memory_read_only": []}


def report(res: dict[str, Any]) -> dict[str, Any]:
    from backend.core import store

    out = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "mode": res["mode"], "summary": summarise(res["core"]),
           "by_category": {}, "memory": {}, "cases": res["core"] + res["memory_off"] + res["memory_read_only"]}
    for cat in sorted({r["category"] for r in res["core"]}):
        out["by_category"][cat] = summarise([r for r in res["core"] if r["category"] == cat])
    if res["memory_off"]:
        out["memory"] = {"off": summarise(res["memory_off"]), "read_only": summarise(res["memory_read_only"]),
                         "replayed": sum(r["replayed"] for r in res["memory_read_only"])}
    d = Path(store.STATE_DIR) / "evals"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"golden_{res['mode']}_{time.strftime('%Y%m%d_%H%M%S')}.json").write_text(json.dumps(out, indent=2), "utf-8")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--base", default="http://localhost:8010")
    ap.add_argument("--user", default="")
    a = ap.parse_args()
    res = live(a.base, a.user) if a.live else offline()
    rep = report(res)
    s = rep["summary"]
    print(f"\nGolden eval ({rep['mode']}): {s['cases']} cases · pass rate {s['pass_rate']:.0%} · "
          f"{s['tool_calls_per_task']} tool calls/task · {s['context_tokens_per_task']} context tokens/task · "
          f"p50 {s['latency_ms_p50']} ms · p95 {s['latency_ms_p95']} ms")
    for cat, v in rep["by_category"].items():
        print(f"  {cat:<18} {v['cases']:>2} cases  pass {v['pass_rate']:.0%}  tools {v['tool_calls_per_task']}  p50 {v['latency_ms_p50']} ms")
    if rep["memory"]:
        o, r = rep["memory"]["off"], rep["memory"]["read_only"]
        print(f"  repeat tasks, memory OFF      : pass {o['pass_rate']:.0%}  tools {o['tool_calls_per_task']}  tokens {o['context_tokens_per_task']}  p50 {o['latency_ms_p50']} ms")
        print(f"  repeat tasks, memory READ-ONLY: pass {r['pass_rate']:.0%}  tools {r['tool_calls_per_task']}  tokens {r['context_tokens_per_task']}  p50 {r['latency_ms_p50']} ms  (replayed {rep['memory']['replayed']})")
    failed = [c for c in rep["cases"] if not c["pass"]]
    for c in failed:
        print(f"  FAIL {c['run']}/{c['id']}: {'; '.join(c['fails'])}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
