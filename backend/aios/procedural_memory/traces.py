"""Layer 1, traces: one adapter around the agent's tool loop records every run as an ordered list of
tool calls joined to their (summarised) results, the objects touched, verification checks and a real
exit code. Everything is scrubbed before it is stored (see scrub.py)."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from backend.aios.procedural_memory import scrub, store, targets


def _touched(result: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if not isinstance(result, dict):
        return out
    for key, val in result.items():
        if isinstance(val, list):
            for item in val[:50]:
                if isinstance(item, dict):
                    ref = item.get("ref") or item.get("number") or item.get("id") or item.get("cite")
                    if ref is not None:
                        out.append(scrub.ref_hash(key.rstrip("s") or key, ref))
        elif key == "document" and isinstance(val, dict) and val.get("cite"):
            out.append(scrub.ref_hash("document", val["cite"]))
    return out


@dataclass
class TraceRecorder:
    """Attach to a Run: `on_call` is invoked by Run.call for every tool call, in order."""
    q: str
    principal_audit_id: str
    t0: float = field(default_factory=time.perf_counter)
    calls: list[dict[str, Any]] = field(default_factory=list)
    touched: list[dict[str, str]] = field(default_factory=list)
    checks: list[dict[str, Any]] = field(default_factory=list)
    slots: dict[str, str] = field(default_factory=dict)
    tokens: int = 0
    memory_used: bool = False
    procedure_id: str | None = None

    def on_call(self, step: Any, out: dict[str, Any], ms: float, tier: str) -> None:
        const, slot_names = scrub.split_args(step.args)
        self.slots.update(scrub.slot_values(step.args))
        status = out.get("status") or "error"
        result = out.get("result") if status == "ok" else None
        empty = isinstance(result, dict) and not any(isinstance(v, list) and v for k, v in result.items()
                                                     if k not in ("missing", "granted_scopes", "errors"))
        self.calls.append({"seq": len(self.calls) + 1, "tool": step.tool, "target": targets.target_of(step.tool), "tier": tier,
                           "describes": targets.describe(step.tool)[:160], "args": const, "slots": slot_names,
                           "status": status, "empty": bool(empty), "retry": bool(getattr(step, "retry_of", None)),
                           "result": _summary(out), "ms": ms})
        self.touched += _touched(result)

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.checks.append({"check": name, "ok": bool(ok), "detail": detail[:120]})

    @property
    def exit_code(self) -> int:
        """0 success | 1 partial (a step's final attempt failed, or a check failed) | 2 nothing worked | 3 waiting for approval."""
        if any(c["status"] == "approval_required" for c in self.calls):
            return 3
        if not any(c["status"] in ("ok", "drafted") for c in self.calls):
            return 2
        final: dict[str, dict[str, Any]] = {}
        for c in self.calls:
            final[c["target"]] = c
        if any(c["status"] not in ("ok", "drafted") for c in final.values()) or any(not c["ok"] for c in self.checks):
            return 1
        return 0

    def template(self) -> str:
        return scrub.intent_template(self.q, self.slots)

    def save(self) -> dict[str, Any]:
        tmpl = self.template()
        row = {"trace_id": uuid.uuid4().hex[:20], "actor_audit_id": self.principal_audit_id, "intent": tmpl,
               "intent_key": scrub.intent_key(tmpl), "calls": self.calls, "touched": self.touched[:100], "checks": self.checks,
               "exit_code": self.exit_code, "memory_used": int(self.memory_used), "procedure_id": self.procedure_id,
               "tool_calls": len(self.calls), "tokens": self.tokens, "ms": round((time.perf_counter() - self.t0) * 1000, 1)}
        from backend.core.store import now

        with store.LOCK, store.conn() as c:
            c.execute("""insert into pm_traces (trace_id, actor_audit_id, intent, intent_key, calls_json, touched_json, checks_json,
                         exit_code, memory_used, procedure_id, tool_calls, tokens, ms, created_at) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (row["trace_id"], row["actor_audit_id"], tmpl, row["intent_key"], json.dumps(self.calls),
                       json.dumps(row["touched"]), json.dumps(self.checks), row["exit_code"], row["memory_used"],
                       self.procedure_id, row["tool_calls"], self.tokens, row["ms"], now()))
            c.commit()
        return row


def _summary(out: dict[str, Any]) -> str:
    from backend.aios import gate

    if out.get("status") == "ok":
        return gate.summarize(out.get("result"))
    return str(out.get("status") or "error")
