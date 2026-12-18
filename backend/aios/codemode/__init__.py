"""Code Mode: a sub-agent composes several tool calls as one typed script, run in an isolated sandbox; every call is
executed on the host by the credential proxy. Only the script's condensed return and the documents actually read go
back to the model; a requested change stops the script and waits for the person's review."""

from __future__ import annotations

import json
import os
import types
from dataclasses import dataclass, field
from typing import Any, Iterable

from backend.aios.codemode import mcp_credential_proxy, sandbox_runner, sdk_generator


def available() -> bool:
    if (os.environ.get("COSMO_CODEMODE") or "on").strip().lower() in ("0", "off", "false", "no"):
        return False
    return sandbox_runner.available()


@dataclass
class CodeModeResult:
    status: str                                   # ok | halted | error | timeout | unavailable
    value: Any = None                             # what the script returned (already condensed by the script)
    condensed: dict[str, Any] = field(default_factory=dict)   # what goes back into the model's context
    sources: list[dict[str, Any]] = field(default_factory=list)  # documents actually read and cited, from the host record
    os_action: dict[str, Any] | None = None       # a staged change waiting for review
    pending: dict[str, Any] | None = None         # the review thread paused at interrupt()
    calls: list[dict[str, Any]] = field(default_factory=list)   # host record: tool, args, full output (never in context)
    error: str = ""
    ms: float = 0.0
    sdk_chars: int = 0
    raw_schema_chars: int = 0


def _provenance_for(question: str):
    from backend.aios import agent, gate, untrusted

    def prov(tool: str) -> str:
        t = gate.REGISTRY.get(tool)
        if t is None or t.tier.value == "READ":
            return untrusted.MODEL
        return untrusted.USER_INTENT if agent.user_asked_for(tool, question) else untrusted.MODEL
    return prov


def sources_of(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Source cards built from what the host actually read (never from what a script claims)."""
    from backend.aios import agent

    run = types.SimpleNamespace(calls=[(c["tool"], c["args"], (c["out"] or {}).get("result") if (c["out"] or {}).get("status") == "ok"
                                        else None) for c in calls])
    return agent._document_cards(run)


def run_script(actor_id: str, principal: Any, script: str, *, question: str = "", prefixes: Iterable[str] | None = None,
               limits: sandbox_runner.Limits | None = None) -> CodeModeResult:
    from backend.aios import observability as obs

    specs = sdk_generator.catalog(principal, prefixes)
    proxy = mcp_credential_proxy.CredentialProxy(actor_id, principal, {s.tool for s in specs}, _provenance_for(question))
    with obs.span("codemode.sandbox", obs.CHAIN, codemode__tools=len(specs)) as sp:
        res = sandbox_runner.run(script, sdk_generator.runtime_js(specs), proxy.handle, limits)
        sp.set_attribute("codemode.status", res.status)
        sp.set_attribute("codemode.calls", res.calls)
    sources = sources_of(proxy.calls)
    out = CodeModeResult(res.status, res.value, calls=proxy.calls, error=res.error, ms=res.ms, sources=sources,
                         sdk_chars=len(sdk_generator.typescript(specs)), raw_schema_chars=sdk_generator.raw_schema_size(specs))
    if res.status == "halted":
        out.os_action = proxy.os_action()
        from backend.aios import kernel

        if kernel.enabled():
            from backend.aios.kernel import review

            out.pending = review.open_review(actor_id, out.os_action)
    _learn(principal, question, script, res.status, proxy)
    value = json.dumps(res.value, default=str)
    out.condensed = {"status": res.status, "result": json.loads(value) if len(value) <= 4000 else value[:4000] + "…",
                     "documents": [{"cite": c.get("cite"), "title": c.get("label") or c.get("title", "")} for c in sources],
                     **({"waiting_for_approval": (out.os_action or {}).get("summary")} if out.os_action else {}),
                     **({"error": res.error} if res.error else {})}
    return out


def _learn(principal: Any, question: str, script: str, status: str, proxy: Any) -> None:
    """Successful scripts become training trajectories; a success after a tool failure becomes a recovery event."""
    import logging

    try:
        from backend.aios.improvement import fast_loop, trajectory_exporter

        calls = [{"seq": c.get("seq", 0), "tool": c["tool"], "args": c.get("args") or {}} for c in proxy.calls]
        if status == "ok" and calls:
            trajectory_exporter.record_code_mode(principal, question, script, calls, recovered=bool(proxy.failures))
        if status == "ok" and proxy.failures and any(c["seq"] > proxy.failures[0]["seq"] for c in calls):
            fast_loop.capture("codemode_recovery", principal, {"question": question[:300], "script": script[:6000], "calls": calls,
                                                               "failures": proxy.failures})
    except Exception:
        logging.getLogger("cosmo.improvement").exception("could not record the Code Mode run")


def compose(steps: list[dict[str, Any]], specs: list[sdk_generator.ToolSpec]) -> str:
    """A typed script for a fixed list of steps: each call in order, every result condensed before it is returned."""
    by_tool = {s.tool: s for s in specs}
    lines = ["const out: Record<string, unknown> = {};"]
    for i, st in enumerate(steps):
        spec = by_tool.get(st["tool"])
        if spec is None:
            continue
        lines.append(f"out[{json.dumps(f'{i}:{st['tool']}')}] = condense(await {spec.path}({json.dumps(st.get('args') or {})}));")
    lines.append("return out;")
    return "\n".join(lines)


def run_steps(actor_id: str, principal: Any, steps: list[dict[str, Any]], *, question: str = "",
              prefixes: Iterable[str] | None = None) -> CodeModeResult:
    specs = sdk_generator.catalog(principal, prefixes)
    return run_script(actor_id, principal, compose(steps, specs), question=question, prefixes=prefixes)
