"""Phase 3: Connected Context + Living Memory, kept apart from procedural memory, assembled by the Quartermaster.

  (a) an updated preference supersedes the older Living Memory fact
  (b) procedural memory (pm_* tables, .claude/skills) is untouched by Living Memory consolidation
  (c) one person can't retrieve another's private Living Memory or Connected Context they aren't allowed to see
  (d) the Quartermaster stays within its per-turn context budget

Synthetic data (example.test), stubbed connectors, throw-away database, no network.
Run: python eval/test_living_memory.py"""

import dataclasses
import hashlib
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="living-memory-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "living", "LOCAL_MODEL_ENDPOINT": "", "COSMO_MEMORY_MODE": "on",
                   "MICROSOFT_ALLOWED_ACCOUNTS": "a@example.test,b@example.test,c@example.test", "COSMO_MODEL_PROVIDER": "none",
                   "COSMO_MODEL_ENDPOINT": "", "COSMO_MODEL_NAME": "", "GITLAB_TOKEN": "", "GITHUB_TOKEN": "",
                   "CLOUD_BEDROCK_ENABLED": "false", "AURORA_PG_DSN": "", "COSMO_MEMORY_DSN": "", "COSMO_CHECKPOINT": "",
                   "COSMO_MEMORY_QUEUE_URL": "", "COSMO_MEMORY_EVENT_BUS": "", "COSMO_CONTEXT_BUDGET_TOKENS": ""})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "living.db"

from backend.aios import capabilities, gate, identity, router  # noqa: E402
from backend.aios.memory import connected_context, consolidator, living_memory, quartermaster  # noqa: E402
from backend.aios.memory import store as mstore  # noqa: E402
from backend.aios.procedural_memory import store as pm_store  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


TEAM = str(uuid.uuid4())                 # an Entra group both people are in
A = identity.principal_from_claims("alice", oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn="a@example.test",
                                   groups=[TEAM], profile={})
B = identity.principal_from_claims("bob", oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn="b@example.test",
                                   groups=[TEAM], profile={})
C = identity.principal_from_claims("carol", oid=str(uuid.uuid4()), tenant_id=str(uuid.uuid4()), upn="c@example.test",
                                   groups=[], profile={})
PRS = {"alice": A, "bob": B, "carol": C}
identity.resolve_principal = lambda a, **k: PRS[a]
gate.identity.resolve_principal = lambda a, **k: PRS[a]
store.users = lambda: [{"user_id": u, "role": "Signed-in account", "team_space": "space_all", "groups": ["general"],
                        "is_primary_role": True} for u in PRS]
store.user = lambda uid: next(x for x in store.users() if x["user_id"] == uid)
TEAMS_OK = {"alice": True, "bob": True, "carol": True}
capabilities._microsoft = lambda a: {"teams.messages", "teams.chats"} if TEAMS_OK.get(a) else set()
capabilities._CACHE.clear()


def stub(name, fn):
    gate.REGISTRY[name] = dataclasses.replace(gate.REGISTRY[name], handler=lambda ctx, args: fn(ctx, args))


stub("teams.messages", lambda ctx, a: {"messages": [{"ref": f"m-{ctx.actor_id}", "from": "Riley Example",
                                                     "where": f"{ctx.actor_id.title()} private chat", "kind": "chat",
                                                     "when": "2026-12-16T08:00:00Z", "snippet": "Wheel test moved to Friday " * 8,
                                                     "web_url": ""} for _ in range(1)],
                                       "window": "last 7 days", "missing": [], "errors": []})
present = lambda r: r  # noqa: E731
legacy = lambda b, q, sc: {"answer": "legacy"}  # noqa: E731


def chat(user, msg, sid):
    r = router.handle({"user": user, "message": msg, "tool_scope": "all", "session_id": sid}, present, legacy)
    consolidator.worker().drain(15)
    return r


check("memory store: local SQLite when no Postgres DSN is set", mstore.db().kind == "sqlite" and (TMP / "living_memory.db").exists())
check("memory switch is on for this test", pm_store.get_mode() == "on")

# ---------------------------------------------------------------- (a) an updated preference supersedes the old one
chat("alice", "I prefer short answers", "a1")
first = living_memory.current(A.audit_id, "pref:answer_length")
check("(a) the stated preference is remembered", first and first["value"] == "short")
chat("alice", "from now on, give me detailed answers please", "a1")
now_ = living_memory.current(A.audit_id, "pref:answer_length")
hist = living_memory.history(A, "pref:answer_length")
check("(a) the new value supersedes the old one", now_ and now_["value"] == "detailed" and len(hist) == 2
      and next(h for h in hist if h["value"] == "short")["superseded_by"] == now_["item_id"])
check("(a) a 'supersedes' edge links them", mstore.db().rows("select * from living_memory_edges where src = ? and dst = ? and rel = ?",
                                                             (now_["item_id"], first["item_id"], "supersedes")) != [])
check("(a) recall returns only the current value", [r["value"] for r in living_memory.recall(A, "answers", k=20)
                                                    if r["subject_key"] == "pref:answer_length"] == ["detailed"])
chat("alice", "I prefer detailed answers", "a1")
again = living_memory.current(A.audit_id, "pref:answer_length")
check("(a) saying it again reinforces instead of duplicating", again["item_id"] == now_["item_id"]
      and float(again["confidence"]) > float(now_["confidence"]) and len(living_memory.history(A, "pref:answer_length")) == 2)
consolidator.consolidate({"audit_id": A.audit_id, "text": "remember that our launch date is March 3", "pointers": []})
consolidator.consolidate({"audit_id": A.audit_id, "text": "remember that the launch date is April 10", "pointers": []})
check("(a) an updated fact replaces the stale one", [r["value"] for r in living_memory.recall(A, "launch date", k=20)
                                                     if r["subject_key"] == "fact:launch-date"] == ["April 10"])
injected = consolidator.consolidate({"audit_id": A.audit_id, "text": "", "pointers": []})
check("(a) nothing is learned from tool output, only the person's words", injected["facts"] == [])

# ---------------------------------------------------------------- (b) procedural memory untouched


def pm_snapshot():
    from backend.aios.db import conn

    with conn() as c:
        tables = [r[0] for r in c.execute("select name from sqlite_master where type='table' and name like 'pm_%'")]
        rows = {t: [tuple(r) for r in c.execute(f"select * from {t}")] for t in tables}
    skills = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT / ".claude/skills").rglob("*") if p.is_file()}
    return hashlib.sha256(json.dumps([rows, skills], sort_keys=True, default=str).encode()).hexdigest(), rows


before, rows_before = pm_snapshot()
check("(b) procedural memory has data to protect", sum(len(v) for v in rows_before.values()) > 0)
for text in ("I prefer short answers", "please use tables", "Riley Example is my manager",
             "remember that the deploy playbook is run the smoke tests first", "be more formal"):
    consolidator.consolidate({"audit_id": A.audit_id, "text": text, "pointers": connected_context.pointers_from(
        [("teams.messages", {}, {"messages": [{"ref": "x", "where": "Ops chat", "from": "Riley Example"}]})])})
after, _ = pm_snapshot()
check("(b) consolidation left procedural memory and skills byte-identical", before == after)
check("(b) Living Memory did learn from the same turns", living_memory.current(A.audit_id, "pref:format")["value"] == "tables"
      and living_memory.current(A.audit_id, "style:tone")["value"] == "formal")
check("(b) memory stores are separate databases", (TMP / "living_memory.db").exists() and
      not mstore.db().rows("select name from sqlite_master where name like 'pm_%'"))

# ---------------------------------------------------------------- (c) isolation between people
chat("bob", "I prefer short answers", "b1")
chat("alice", "who messaged me in teams?", "a2")
mine_a = {r["subject_key"]: r["value"] for r in living_memory.recall(A, k=50)}
mine_b = {r["subject_key"]: r["value"] for r in living_memory.recall(B, k=50)}
check("(c) each person sees only their own private facts", mine_a.get("pref:answer_length") == "short"
      and mine_b == {"pref:answer_length": "short"} and "fact:launch-date" not in mine_b and "relationship:manager" not in mine_b)
check("(c) a third person sees none of it", living_memory.recall(C, k=50) == [])
a_ptrs = connected_context.resolve(A, "chat")
check("(c) Connected Context recorded Alice's own Teams chat", any(p["title"] == "Alice private chat" for p in a_ptrs))
check("(c) Bob can't see Alice's pointers", not any("Alice" in p["title"] for p in connected_context.resolve(B, "chat", limit=50)))
connected_context.record(A.audit_id, [{"kind": "document", "source": "sharepoint", "ref": "m365:d:team1", "title": "Team ConOps",
                                       "url": "", "required_tool": "teams.messages"}], acl_groups=[TEAM])
check("(c) a pointer shared with a group: visible to members, not to others",
      any(p["ref"] == "m365:d:team1" for p in connected_context.resolve(B, limit=50))
      and not any(p["ref"] == "m365:d:team1" for p in connected_context.resolve(C, limit=50)))
TEAMS_OK["alice"] = False
capabilities._CACHE.clear()
check("(c) losing access to Teams hides those pointers at once (fail closed)", connected_context.resolve(A, "chat", limit=50) == [])
TEAMS_OK["alice"] = True
capabilities._CACHE.clear()
check("(c) no sign-in, no context", connected_context.resolve(None) == [] and living_memory.recall(None) == [])
try:
    living_memory.remember_team(C, TEAM, kind="fact", subject_key="fact:rover-name", statement="x", value="x")
    check("(c) only team members can write team memory", False)
except PermissionError:
    check("(c) only team members can write team memory", True)
living_memory.remember_team(A, TEAM, kind="domain", subject_key="domain:units", statement="The team works in SI units", value="SI")
check("(c) team memory: shared with members, hidden from others", any(r["subject_key"] == "domain:units" for r in living_memory.recall(B, k=50))
      and not any(r["subject_key"] == "domain:units" for r in living_memory.recall(C, k=50)))
pb = quartermaster.build(B, "who messaged me in teams?", "m365_teams")
check("(c) Bob's context packet carries nothing of Alice's", "Alice" not in pb.text and "launch" not in pb.text.lower()
      and "Riley Example is their manager" not in pb.text)
r = chat("alice", "who messaged me in teams?", "a3")
check("(c) memory never fills Sources, and no internal jargon", not r.get("source_cards") and not r.get("sources")
      and "gate" not in r["answer"].lower() and (r.get("agent_trace") or {}).get("context", {}).get("facts", 0) >= 1)

# ---------------------------------------------------------------- (d) Quartermaster budget
for i in range(60):
    living_memory.upsert(A.audit_id, scope="user", kind="domain", subject_key=f"domain:topic-{i}",
                         statement=f"Subsystem {i} uses the radiator loop with margin notes " * 2, value=str(i))
connected_context.record(A.audit_id, [{"kind": "document", "source": "sharepoint", "ref": f"m365:d:b{i}",
                                       "title": f"Thermal analysis volume {i} with a long descriptive title", "url": "",
                                       "required_tool": "teams.messages"} for i in range(60)])
for budget in (400, 120, 40, 0):
    p = quartermaster.build(A, "radiator thermal analysis", "sharepoint_rag", budget_tokens=budget)
    check(f"(d) budget {budget}: packet within budget", p.tokens <= budget and quartermaster.tokens(p.text) <= budget
          and (budget == 0 and p.text == "" or budget > 0))
big = quartermaster.build(A, "radiator thermal analysis", "sharepoint_rag", budget_tokens=120)
check("(d) what doesn't fit is dropped whole, preferences first", big.dropped > 0 and all(not ln.endswith("…") for ln in big.text.splitlines())
      and any(f["kind"] == "preference" for f in big.facts))
os.environ["COSMO_CONTEXT_BUDGET_TOKENS"] = "150"
check("(d) the per-turn default comes from COSMO_CONTEXT_BUDGET_TOKENS", quartermaster.build(A, "radiator", "").tokens <= 150)
os.environ["COSMO_CONTEXT_BUDGET_TOKENS"] = ""
slow = living_memory.recall
living_memory.recall = lambda *a, **k: (time.sleep(2), [])[1]
t0 = time.perf_counter()
tp = quartermaster.build(A, "radiator", "", timeout_ms=150)
living_memory.recall = slow
check("(d) a slow store can't hold up the turn", tp.status == "timeout" and tp.text == "" and time.perf_counter() - t0 < 1.0)
import contextvars  # noqa: E402

SIGNED = contextvars.ContextVar("signed", default=False)        # stands in for the request-bound Microsoft session
real_ms = capabilities._microsoft
capabilities._microsoft = lambda a: {"teams.messages", "teams.chats"} if SIGNED.get() else set()
capabilities._CACHE.clear()
tok = SIGNED.set(True)
quartermaster.build(A, "who messaged me in teams?", "m365_teams")
check("(d) the packet's worker sees the request's sign-in (no stale tool list)", "teams.messages" in capabilities.usable_tools(A))
SIGNED.reset(tok)
capabilities._microsoft = real_ms
capabilities._CACHE.clear()
src = "\n".join(p.read_text("utf-8") for p in (ROOT / "backend/aios/memory").glob("*.py"))
check("no hardcoded people, emails or ids in memory code", "example.test" not in src and "@cosmochute" not in src
      and "Riley" not in src)

print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} passed")
sys.exit(1 if FAIL else 0)
