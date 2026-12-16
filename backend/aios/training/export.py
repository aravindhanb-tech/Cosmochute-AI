"""Scrubbed, versioned exporter of Cosmo Model OS-loop trajectories.

Sources
  aios_turns  one row per chat turn (session_state.record_turn): the scrubbed request template, the session-state
              view the model saw, the decision taken (mode + calls), the route, the exit code, follow-up flag.
  pm_traces   Layer-1 procedural traces: which tool calls actually succeeded for an intent.
  golden      eval/golden/cases.json conversation cases as zero-tool anchors.
Turns are grouped by conversation into multi-turn trajectories, so the model learns stateful follow-ups, tool /
RAG / ontology choice, procedure reuse, grounded citations and clean refusals. Nothing is exported while learning
is off. Every record is scrubbed (titles become placeholders, people's names are dropped) and then *rejected* if
anything that looks like a token, email, URL, local path, GUID or long id survives.

Output: state/training/datasets/<version>/{sft.jsonl, rlvr.jsonl, trajectories.jsonl, manifest.json}
  sft.jsonl           {"task": "decision", "system", "input", "output"}       input = {request, session_state, procedural_memory}
  rlvr.jsonl          {"task_id", "kind": decision|followup, "prompt", "input", "verifier": {...}}   (rewards.py)
  trajectories.jsonl  {"trajectory_id", "turns": [{input, output, route, exit_code}]}
    python -m backend.aios.training.export [--out DIR] [--no-golden]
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

SCHEMA_VERSION = 2
_LEAK = [re.compile(p) for p in (r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", r"https?://", r"eyJ[\w-]{10,}\.[\w-]{10,}", r"\b(?:gh[pousr]|glpat|sk|xox[bp])[-_][\w-]{12,}",
                                 r"(?<![\w])[A-Za-z]:\\{1,2}[\w$ .-]", r"/(?:home|Users|tmp|var|mnt)/", r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
                                 r"\b[A-Za-z0-9+/=_-]{40,}\b", r"entra:")]
_KEEP_ARGS = {"ref", "number", "cite", "run_id", "pipeline_id", "req_id", "obj_id", "kind", "state", "start", "end", "days", "window",
              "query", "focus", "channel"}


def leaks(text: str) -> list[str]:
    return [rx.pattern for rx in _LEAK if rx.search(text)]


def _strings(v: Any):
    if isinstance(v, str):
        yield v
        if v[:1] in "{[":                      # JSON carried inside a field (input / output): scan its own strings too
            try:
                yield from _strings(json.loads(v))
            except ValueError:
                pass
    elif isinstance(v, dict):
        for k, x in v.items():
            yield str(k)
            yield from _strings(x)
    elif isinstance(v, (list, tuple)):
        for x in v:
            yield from _strings(x)


def _clean(rec: dict[str, Any]) -> dict[str, Any] | None:
    """Reject the record if any raw string in it (not its JSON escaping) looks like a secret, address or path."""
    return None if any(leaks(t) for t in _strings(rec)) else rec


def _rows(sql: str) -> list[dict[str, Any]]:
    from backend.aios.db import conn

    with conn() as c:
        try:
            return [dict(r) for r in c.execute(sql).fetchall()]
        except Exception:
            return []      # table not created yet on this install


def scrub_view(view: dict[str, Any], names: dict[str, str] | None = None) -> dict[str, Any]:
    """Session-state view for training: kinds, hashed refs, numbers and states only. Titles become numbered
    placeholders (shared with the decision through `names`) and people's names are dropped."""
    names = {} if names is None else names

    def title(t: Any) -> str:
        t = str(t or "")
        if not t:
            return ""
        return names.setdefault(t, f"{{title_{len(names) + 1}}}")

    def ent(e: dict[str, Any]) -> dict[str, Any]:
        out = {k: e[k] for k in ("kind", "ref", "provider", "state") if k in e}
        if "title" in e:
            out["title"] = title(e["title"])
        return out

    return {"focus": [ent(e) for e in view.get("focus") or []], "recent": [ent(e) for e in view.get("recent") or []],
            "last_lookup": [{"tool": x.get("tool"), "args": {k: v for k, v in (x.get("args") or {}).items() if k in ("days", "window", "state")}}
                            for x in view.get("last_lookup") or [] if isinstance(x, dict)],
            "turns": view.get("turns") or []}


def scrub_decision(d: dict[str, Any], names: dict[str, str] | None = None) -> dict[str, Any]:
    from backend.aios.procedural_memory import scrub

    names = names or {}
    calls = []
    for c in d.get("calls") or []:
        args = {k: v for k, v in (c.get("args") or {}).items() if k in _KEEP_ARGS}
        for k in ("query", "focus", "channel"):
            if k in args:
                v = str(args[k])
                args[k] = names.get(v) or next((ph for t, ph in names.items() if t and t.lower() in v.lower()), None) \
                    or ("{text}" if len(v.split()) > 1 or v[:1].isupper() else scrub.scrub_text(v)[:60])
        calls.append({"tool": c.get("tool"), "args": args})
    return {"mode": d.get("mode") or ("live" if calls else "chat"), "calls": calls}


def _model_input(intent: str, view: dict[str, Any], memory: str = "") -> str:
    return json.dumps({"request": intent, "session_state": view, "procedural_memory": memory}, ensure_ascii=False, sort_keys=True)


def build(include_golden: bool = True, allowed_tools: list[str] | None = None
          ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    from backend.aios import gate, session_state
    from backend.aios.slm import cosmo

    sft: list[dict[str, Any]] = []
    rlvr: list[dict[str, Any]] = []
    trajs: list[dict[str, Any]] = []
    dropped = {"leak": 0, "unusable": 0, "write": 0}
    allowed = allowed_tools or sorted(n for n, t in gate.REGISTRY.items() if t.tier.value != "WRITE" and not n.startswith("test."))
    system = cosmo.system_prompt(allowed)

    def add(lst: list[dict[str, Any]], rec: dict[str, Any]) -> bool:
        r = _clean(rec)
        if r is None:
            dropped["leak"] += 1
            return False
        lst.append(r)
        return True

    # Which tools a procedure actually used successfully, per scrubbed intent (Layer 1).
    good: dict[str, list[str]] = {}
    for t in _rows("select intent, calls_json from pm_traces where exit_code in (0, 3) order by created_at"):
        calls = json.loads(t["calls_json"] or "[]")
        good[t["intent"]] = [c["tool"] for c in calls if c.get("status") == "ok"]

    # Multi-turn trajectories from session-state turns, grouped by conversation.
    by_conv: dict[str, list[dict[str, Any]]] = {}
    for row in session_state.turns():
        by_conv.setdefault(row["state_key"], []).append(row)
    for key, rows in by_conv.items():
        tid = "t-" + hashlib.sha256(key.encode()).hexdigest()[:16]
        steps = []
        for row in rows:
            try:
                names: dict[str, str] = {}
                view = scrub_view(json.loads(row["state_json"] or "{}"), names)
                dec = scrub_decision(json.loads(row["decision_json"] or "{}"), names)
            except ValueError:
                dropped["unusable"] += 1
                continue
            if any(c["tool"] in gate.REGISTRY and gate.REGISTRY[c["tool"]].tier.value == "WRITE" for c in dec["calls"]):
                dropped["write"] += 1          # WRITE is never a model decision: it is staged from the user's own words
                continue
            if int(row["exit_code"]) not in (0, 2):  # 0 ok; 2 a clean "I don't know"; failures are not targets
                dropped["unusable"] += 1
                continue
            if dec["mode"] == "rag" and not int(row["citations_ok"]):
                dropped["unusable"] += 1
                continue
            inp = _model_input(row["intent"], view)
            out = json.dumps({**dec, "reply": "", "focus_refs": [e["ref"] for e in view["focus"]][:3] if row["followup"] else [],
                              "confidence": 1.0}, sort_keys=True)
            expected = list(dict.fromkeys([c["tool"] for c in dec["calls"]] or good.get(row["intent"], [])))
            kind = "followup" if int(row["followup"]) else "decision"
            if not add(sft, {"task": "decision", "system": system, "input": inp, "output": out}):
                continue
            add(rlvr, {"task_id": f"{tid}-{row['turn_id']}", "kind": kind, "prompt": row["intent"], "input": inp,
                       "verifier": {"expected_tools": expected, "focus": view["focus"] if kind == "followup" else [],
                                    "allowed_tools": allowed, "exit_code": int(row["exit_code"]) if int(row["exit_code"]) == 0 else 0}})
            steps.append({"input": inp, "output": out, "route": row["route"], "exit_code": int(row["exit_code"]), "followup": bool(row["followup"])})
        if len(steps) > 1:
            add(trajs, {"trajectory_id": tid, "turns": steps})

    # Anchors: greetings and thanks choose no tools.
    if include_golden:
        root = Path(__file__).resolve().parents[3]
        try:
            cases = json.loads((root / "eval" / "golden" / "cases.json").read_text("utf-8"))["cases"]
        except (OSError, ValueError, KeyError):
            cases = []
        empty = session_state.compact(session_state.empty())
        for c in cases:
            if c.get("category") == "conversation":
                inp = _model_input(c["message"], empty)
                out = {"mode": "chat", "calls": [], "reply": "", "focus_refs": [], "confidence": 1.0}
                add(sft, {"task": "decision", "system": system, "input": inp, "output": json.dumps(out, sort_keys=True)})
                add(rlvr, {"task_id": f"gold-{c['id']}", "kind": "decision", "prompt": c["message"], "input": inp,
                           "verifier": {"expected_tools": [], "allowed_tools": allowed}})
    return sft, rlvr, trajs, dropped


def export(out_root: Path | None = None, include_golden: bool = True) -> dict[str, Any]:
    from backend.aios.procedural_memory import store as pm_store
    from backend.core import store

    mode = pm_store.get_mode()
    if mode == "off":
        return {"exported": False, "reason": "Learning is off, so nothing is exported."}
    sft, rlvr, trajs, dropped = build(include_golden)
    bodies = ["".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in x) for x in (sft, rlvr, trajs)]
    digest = hashlib.sha256("".join(bodies).encode()).hexdigest()
    version = f"v{time.strftime('%Y%m%d_%H%M%S')}_{digest[:8]}"
    out = (out_root or Path(store.STATE_DIR) / "training" / "datasets") / version
    out.mkdir(parents=True, exist_ok=True)
    for name, body in zip(("sft.jsonl", "rlvr.jsonl", "trajectories.jsonl"), bodies):
        (out / name).write_text(body, "utf-8")
    kinds: dict[str, int] = {}
    for r in rlvr:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    manifest = {"version": version, "schema_version": SCHEMA_VERSION, "sha256": digest, "consent_mode": mode,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "sft": len(sft), "rlvr": len(rlvr), "trajectories": len(trajs),
                "rlvr_by_kind": kinds, "dropped": dropped}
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
