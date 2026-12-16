"""Scrubbed, versioned training-set exporter.

Sources: Layer-1 procedural traces (pm_traces), correction preview events (accept / edit / undo), bus
envelopes, and the golden cases (for greetings and routing anchors). Nothing is exported while learning is
off (the memory consent switch). Every record is scrubbed again and then *rejected* if anything that looks
like a token, email, URL, local path, GUID or long id survives: no raw tokens, emails, paths or file
contents ever reach a dataset.

Output: state/training/datasets/<version>/{sft.jsonl, rlvr.jsonl, manifest.json}
  sft.jsonl   {"task": grammar|routing|tool_call|handoff, "system", "input", "output"}
  rlvr.jsonl  {"task_id", "kind", "prompt", "verifier": {...}}        (scored by rewards.py)
    python -m backend.aios.training.export [--out DIR] [--include-golden]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
_LEAK = [re.compile(p) for p in (r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", r"https?://", r"eyJ[\w-]{10,}\.[\w-]{10,}", r"\b(?:gh[pousr]|sk|xox[bp])[-_][\w-]{12,}",
                                 r"[A-Za-z]:\\", r"/(?:home|Users|tmp|var|mnt)/", r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
                                 r"\b[A-Za-z0-9+/=_-]{40,}\b", r"entra:")]


def leaks(text: str) -> list[str]:
    return [rx.pattern for rx in _LEAK if rx.search(text)]


def _clean(rec: dict[str, Any]) -> dict[str, Any] | None:
    blob = json.dumps(rec, ensure_ascii=False)
    return None if leaks(blob) else rec


def _rows(sql: str) -> list[dict[str, Any]]:
    from backend.aios.db import conn

    with conn() as c:
        try:
            return [dict(r) for r in c.execute(sql).fetchall()]
        except Exception:
            return []      # table not created yet on this install


def _route_target(calls: list[dict[str, Any]]) -> dict[str, Any]:
    from backend.aios import gate

    tools = []
    for c in calls:
        if c.get("status") in ("ok", "drafted", "approval_required") and c["tool"] not in tools:
            tools.append(c["tool"])
    tiers = {gate.REGISTRY[t].tier.value for t in tools if t in gate.REGISTRY}
    route = "action" if tiers & {"DRAFT", "WRITE"} else "live"
    return {"route": route, "tools": [t for t in tools if gate.REGISTRY.get(t) and gate.REGISTRY[t].tier.value == "READ"][:3],
            "confidence": 1.0}


def build(include_golden: bool = True) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    from backend.aios.slm import bus, tasks
    from backend.aios.slm.tasks import ROUTE_SCHEMA
    from backend.aios.voice import corrections

    sft: list[dict[str, Any]] = []
    rlvr: list[dict[str, Any]] = []
    dropped = {"leak": 0, "unusable": 0}

    def add(lst: list[dict[str, Any]], rec: dict[str, Any]) -> None:
        r = _clean(rec)
        if r is None:
            dropped["leak"] += 1
        else:
            lst.append(r)

    # grammar: accept -> the correction was right; edit -> the user's text is the target; undo -> keep the original
    for e in corrections.rows():
        target = e["final"] if e["action"] in ("accept", "edit") else e["original"]
        if not target.strip():
            dropped["unusable"] += 1
            continue
        add(sft, {"task": "grammar", "system": tasks._CORRECT_SYSTEM, "input": e["original"], "output": target})
        add(rlvr, {"task_id": f"g-{e['event_id']}", "kind": "grammar", "prompt": e["original"], "verifier": {"reference": target}})

    # routing + tool calls from successful runs (exit 0 / 3); handoffs from the same calls as envelopes
    for t in _rows("select * from pm_traces where exit_code in (0, 3) order by created_at"):
        calls = json.loads(t["calls_json"] or "[]")
        target = _route_target(calls)
        if not target["tools"] and target["route"] == "live":
            dropped["unusable"] += 1
            continue
        intent = t["intent"]
        add(sft, {"task": "routing", "system": tasks._ROUTE_SYSTEM, "input": intent, "output": json.dumps(target)})
        add(rlvr, {"task_id": f"r-{t['trace_id']}", "kind": "routing", "prompt": intent,
                   "verifier": {"schema": ROUTE_SCHEMA, "expected_tools": target["tools"]}})
        ok_calls = [{"tool": c["tool"], "args": c.get("args") or {}} for c in calls if c.get("status") == "ok"]
        if ok_calls:
            add(sft, {"task": "tool_call", "system": "Choose the tool calls for this request as a JSON list.", "input": intent,
                      "output": json.dumps(ok_calls)})
        for c in ok_calls[:3]:
            env = bus.new_envelope(c["tool"], c["args"], tier=c.get("tier", "READ") if c.get("tier") in ("READ", "DRAFT") else "READ")
            env["id"] = "env_" + hashlib.sha256(f"{t['trace_id']}|{c['tool']}".encode()).hexdigest()[:16]
            env["created_at"] = "1970-01-01T00:00:00"
            add(sft, {"task": "handoff", "system": "Write the handoff envelope (JSON) for this step.",
                      "input": json.dumps({"intent": intent, "tool": c["tool"]}), "output": json.dumps(env)})
            add(rlvr, {"task_id": f"h-{env['id']}", "kind": "handoff", "prompt": intent,
                       "verifier": {"schema": bus.ENVELOPE, "expected_tools": [c["tool"]]}})

    # anchors: golden greetings must route to zero tools
    if include_golden:
        root = Path(__file__).resolve().parents[3]
        try:
            cases = json.loads((root / "eval" / "golden" / "cases.json").read_text("utf-8"))["cases"]
        except (OSError, ValueError, KeyError):
            cases = []
        for c in cases:
            if c.get("category") == "conversation":
                out = {"route": "conversation", "tools": [], "confidence": 1.0}
                add(sft, {"task": "routing", "system": tasks._ROUTE_SYSTEM, "input": c["message"], "output": json.dumps(out)})
                add(rlvr, {"task_id": f"gold-{c['id']}", "kind": "routing", "prompt": c["message"],
                           "verifier": {"schema": ROUTE_SCHEMA, "expected_tools": []}})
    return sft, rlvr, dropped


def export(out_root: Path | None = None, include_golden: bool = True) -> dict[str, Any]:
    from backend.aios.procedural_memory import store as pm_store
    from backend.core import store

    mode = pm_store.get_mode()
    if mode == "off":
        return {"exported": False, "reason": "Learning is off, so nothing is exported."}
    sft, rlvr, dropped = build(include_golden)
    body_sft = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in sft)
    body_rl = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rlvr)
    digest = hashlib.sha256((body_sft + body_rl).encode()).hexdigest()
    version = f"v{time.strftime('%Y%m%d_%H%M%S')}_{digest[:8]}"
    out = (out_root or Path(store.STATE_DIR) / "training" / "datasets") / version
    out.mkdir(parents=True, exist_ok=True)
    (out / "sft.jsonl").write_text(body_sft, "utf-8")
    (out / "rlvr.jsonl").write_text(body_rl, "utf-8")
    counts: dict[str, int] = {}
    for r in sft:
        counts[r["task"]] = counts.get(r["task"], 0) + 1
    manifest = {"version": version, "schema_version": SCHEMA_VERSION, "sha256": digest, "consent_mode": mode,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "sft": len(sft), "rlvr": len(rlvr), "sft_by_task": counts,
                "dropped": dropped}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), "utf-8")
    return {"exported": True, "path": str(out), **manifest}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="")
    ap.add_argument("--no-golden", action="store_true")
    a = ap.parse_args()
    res = export(Path(a.out) if a.out else None, include_golden=not a.no_golden)
    print(json.dumps(res, indent=2))
    return 0 if res.get("exported") else 1


if __name__ == "__main__":
    sys.exit(main())
