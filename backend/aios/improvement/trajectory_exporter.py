"""Deep loop: verified end-to-end trajectories, scrubbed, as JSONL for offline SFT + RLVR fine-tuning of the self-hosted
Cosmo model (the Apache 2.0 open-weight base named in model.md).

Recorded while people work (never invented):
  route            the supervisor's routing decision for a turn that finished cleanly
  handoff          a turn that moved between agents (an app switch, a cross-source Code Mode script, Studio reading an app)
  code_mode        a Code Mode script that ran successfully (including ones that recovered from a failure)
  approved_change  a change a person inspected, possibly edited, and approved, which then committed

Export (python -m backend.aios.improvement.trajectory_exporter [--out DIR]):
  sft.jsonl   {"task", "system", "input", "output"}
  rlvr.jsonl  {"task_id", "kind", "prompt", "input", "verifier": {...}}   checked by deterministic verifiers
  manifest.json  counts, drops by reason, scrubber version, base model note
Every record goes through scrub.scrub (tokens, bearer headers, API keys, emails, phones, server secrets, Restricted
document bodies) and then scrub.leaks; if any detector still fires the whole trajectory is dropped (fail closed).
People are pseudonymized per export. Nothing is exported while learning is switched off.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import sys
import uuid
from pathlib import Path
from typing import Any

from backend.aios.improvement import scrub as scrubber
from backend.aios.improvement import store

SCRUBBER_VERSION = "improvement-scrub-1"
_RESTRICTED = {"restricted", "export_controlled", "itar", "cui"}


def _record(principal: Any, kind: str, rec: dict[str, Any], *, verified: bool, data_class: str = "") -> str | None:
    audit = getattr(principal, "audit_id", "") or ""
    if not audit:
        return None
    from backend.aios.procedural_memory import store as pm_store

    if pm_store.get_mode() == "off":
        return None
    tid = "TR-" + uuid.uuid4().hex[:16]
    clean = scrubber.scrub(rec, restricted=data_class.lower() in _RESTRICTED)        # scrubbed already at rest
    with store.LOCK, store.conn() as c:
        c.execute("insert into improvement_trajectories (traj_id, owner_audit_id, kind, record_json, verified, data_class, created_at) "
                  "values (?,?,?,?,?,?,?)", (tid, audit, kind, store.dumps(clean), 1 if verified else 0, data_class, store.now()))
    return tid


def record_turn(principal: Any, question: str, kernel: dict[str, Any], res: dict[str, Any]) -> str | None:
    """One kernel turn: the routing decision and how it ended. Verified only when it finished cleanly."""
    trace = res.get("agent_trace") or {}
    steps = [{"tool": s.get("tool", ""), "status": s.get("status", "")} for s in trace.get("steps") or [] if s.get("tool")]
    failed = any(s["status"] in ("error", "denied") for s in steps)
    clean = (not failed and res.get("route") not in ("denied",) and res.get("special_state") not in ("dont_know", "access_restricted"))
    agents = [kernel.get("domain", "")] + (["code_mode"] if trace.get("code_mode") else [])
    handoff = kernel.get("turn") in ("switch", "cross") or len([a for a in agents if a]) > 1 or kernel.get("domain") == "studio_builder" and bool(steps)
    rec = {"request": question[:1000], "decision": {"domain": kernel.get("domain", ""), "turn_kind": kernel.get("turn", ""),
                                                    "reason": kernel.get("reason", "")},
           "tools": [s["tool"] for s in steps], "agents": [a for a in agents if a], "route": res.get("route", ""),
           "cited_documents": [c.get("cite", "") for c in res.get("source_cards") or []]}
    return _record(principal, "handoff" if handoff else "route", rec, verified=clean, data_class=str(res.get("data_class") or ""))


def record_code_mode(principal: Any, question: str, script: str, calls: list[dict[str, Any]], *, recovered: bool = False) -> str | None:
    rec = {"request": question[:1000], "script": script[:8000], "tools": [c["tool"] for c in calls],
           "arg_keys": [sorted(c.get("args") or {}) for c in calls], "recovered": recovered}
    return _record(principal, "code_mode", rec, verified=True)


def record_approved_change(principal: Any, row: Any) -> str | None:
    """A committed change: what was approved (wording and diff), after any edits the person made."""
    if row["status"] != "committed":
        return None
    params = json.loads(row["params_json"])
    preview = json.loads(row["preview_json"])
    rec = {"tool": row["tool"], "approved": {k: v for k, v in params.items() if isinstance(v, (str, int, float, bool))},
           "diff": str(preview.get("diff") or "")[:6000], "title": str(preview.get("title") or "")}
    return _record(principal, "approved_change", rec, verified=True)


# ---------------------------------------------------------------- export

SYSTEM = {"route": "Pick the agent (sub-graph) and turn kind for this request.",
          "handoff": "Pick the agents for this request and how work moves between them.",
          "code_mode": "Write one TypeScript Code Mode script that answers the request with the typed SDK.",
          "approved_change": "Prepare the change the person asked for, worded the way they approve."}


def _pair(kind: str, rec: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    if kind in ("route", "handoff"):
        sft = {"task": kind, "system": SYSTEM[kind], "input": {"request": rec["request"]},
               "output": {"domain": rec["decision"]["domain"], "turn_kind": rec["decision"]["turn_kind"], "tools": rec["tools"],
                          "agents": rec["agents"]}}
        ver = {"type": "route_match", "domain": rec["decision"]["domain"], "tools": rec["tools"]}
    elif kind == "code_mode":
        sft = {"task": kind, "system": SYSTEM[kind], "input": {"request": rec["request"], "sdk_tools": sorted(set(rec["tools"]))},
               "output": rec["script"]}
        ver = {"type": "tool_sequence", "tools": rec["tools"], "must_run_in_sandbox": True}
    else:
        sft = {"task": kind, "system": SYSTEM[kind], "input": {"tool": rec["tool"], "title": rec["title"]}, "output": rec["approved"]}
        ver = {"type": "fields_match", "tool": rec["tool"], "fields": sorted(rec["approved"])}
    return sft, ver


def build(*, include_unverified: bool = False) -> tuple[list[dict], list[dict], dict[str, Any]]:
    """(sft, rlvr, manifest) from recorded trajectories, scrubbed and checked. Fail closed per trajectory."""
    from backend.aios.procedural_memory import store as pm_store

    manifest: dict[str, Any] = {"scrubber": SCRUBBER_VERSION, "kept": 0, "dropped": 0, "dropped_reasons": {}, "by_kind": {},
                                "base_model": "self-hosted Apache 2.0 open-weight base (see model.md)"}
    if pm_store.get_mode() == "off":
        manifest["note"] = "learning is switched off: nothing exported"
        return [], [], manifest
    rows = store.rows("select * from improvement_trajectories " + ("" if include_unverified else "where verified = 1 ") +
                      "order by created_at, traj_id")
    salt = secrets.token_hex(16)
    owners = {r["owner_audit_id"] for r in rows}
    alias = {o: "person-" + hashlib.sha256((salt + o).encode()).hexdigest()[:10] for o in owners}
    sft, rlvr = [], []
    for r in rows:
        try:
            rec = json.loads(r["record_json"])
            rec = scrubber.scrub(rec, restricted=str(r["data_class"] or "").lower() in _RESTRICTED)
            s, v = _pair(r["kind"], rec)
            blob = json.dumps([s, v], sort_keys=True)
            for o, a in alias.items():
                blob = blob.replace(o, a)
            bad = scrubber.leaks(blob)
            if bad:
                raise ValueError("leak:" + ",".join(bad))
            s, v = json.loads(blob)
        except Exception as e:                          # anything unexpected: drop the whole trajectory
            reason = str(e).split(":")[0] if str(e).startswith("leak") else "invalid"
            if str(e).startswith("leak:"):
                for k in str(e)[5:].split(","):
                    manifest["dropped_reasons"][k] = manifest["dropped_reasons"].get(k, 0) + 1
            else:
                manifest["dropped_reasons"][reason] = manifest["dropped_reasons"].get(reason, 0) + 1
            manifest["dropped"] += 1
            continue
        tid = hashlib.sha256(r["traj_id"].encode()).hexdigest()[:16]
        sft.append(s)
        rlvr.append({"task_id": tid, "kind": r["kind"], "prompt": s["system"], "input": s["input"], "verifier": v})
        manifest["kept"] += 1
        manifest["by_kind"][r["kind"]] = manifest["by_kind"].get(r["kind"], 0) + 1
    return sft, rlvr, manifest


def export(out_dir: Path | None = None) -> dict[str, Any]:
    from backend.core import store as core_store
    from backend.core.store import now

    sft, rlvr, manifest = build()
    version = "improvement-" + now().replace(":", "").replace("-", "")[:15]
    out = Path(out_dir) if out_dir else Path(core_store.STATE_DIR) / "training" / "datasets" / version
    out.mkdir(parents=True, exist_ok=True)
    for name, recs in (("sft.jsonl", sft), ("rlvr.jsonl", rlvr)):
        with open(out / name, "w", encoding="utf-8") as f:
            for x in recs:
                f.write(json.dumps(x, sort_keys=True, ensure_ascii=False) + "\n")
    (out / "manifest.json").write_text(json.dumps({**manifest, "version": version}, indent=2), "utf-8")
    return {**manifest, "out": str(out)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="")
    print(json.dumps(export(Path(ap.parse_args().out) if ap.parse_args().out else None), indent=2))
    sys.exit(0)
