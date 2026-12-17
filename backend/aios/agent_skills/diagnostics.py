"""Live diagnostics for the OS loop, run inside a signed-in request so the user's delegated session is real.

Checks, in order: model provider -> tool schemas -> delegated session + usable tools -> one real READ tool call ->
one real model round trip (tool_use -> tool_result -> final answer). Output is structured, with no tokens,
emails or file contents.
"""

from __future__ import annotations

import re
import time
from typing import Any


def _check(name: str, ok: bool, detail: str = "", **extra: Any) -> dict[str, Any]:
    return {"check": name, "ok": bool(ok), "detail": detail, **extra}


def verify(actor_id: str, principal: Any, roundtrip: bool = True, client: Any = None) -> dict[str, Any]:
    from backend.aios import agent, capabilities, gate, llm_loop

    out: list[dict[str, Any]] = []
    d = llm_loop.diagnose()
    prov = llm_loop.provider_for("general")
    out.append(_check("model provider", prov.ready, f"{d['active']} · {d['model']}" if prov.ready else "; ".join(prov.problems),
                      bedrock=d["bedrock"], small_model=d["small_model"]))

    capabilities.clear()
    usable = sorted(capabilities.usable_tools(principal))
    specs = llm_loop.tool_specs(usable)
    bad = [s["name"] for s in specs if not re.match(r"^[a-zA-Z0-9_-]{1,64}$", s["name"]) or s["schema"].get("type") != "object"
           or any(k not in ("type", "properties", "required", "items", "enum", "description") for k in s["schema"])]
    out.append(_check("tool schemas", not bad, f"{len(specs)} tool schema(s) normalized" + (f"; invalid: {bad}" if bad else "")))

    try:
        from backend.connectors import ms_oauth

        ms = ms_oauth.is_connected(actor_id)
        scopes = ms_oauth.token_scopes(actor_id).get("scopes", []) if ms else []
    except Exception as e:
        ms, scopes = False, []
        out.append(_check("microsoft session", False, f"{type(e).__name__}"))
    else:
        out.append(_check("microsoft session", ms, f"{len(scopes)} delegated scope(s) on the token" if ms else
                          "No Microsoft session in this request: sign in again.", scopes=sorted(scopes)))
    by_source: dict[str, list[str]] = {}
    for n in usable:
        by_source.setdefault(gate.REGISTRY[n].source, []).append(f"{n} ({gate.REGISTRY[n].tier.value})")
    out.append(_check("usable tools", bool(usable), f"{len(usable)} tool(s) from live credentials", by_source=by_source))

    probe = next((t for t in ("calendar.meetings", "github.list_prs", "gitlab.list_mrs", "teams.directory") if t in usable), None)
    if probe:
        t0 = time.perf_counter()
        try:
            r = gate.invoke(actor_id, probe, {"when": "past", "days_back": 7} if probe == "calendar.meetings" else {}, principal=principal)
            res = r.get("result") or {}
            n = len(res.get("meetings") or res.get("items") or res.get("teams") or [])
            out.append(_check("live tool call", r.get("status") == "ok", f"{probe}: {r.get('status')}, {n} item(s)",
                              ms=round((time.perf_counter() - t0) * 1000, 1)))
        except Exception as e:
            out.append(_check("live tool call", False, f"{probe}: {type(e).__name__}: {str(e)[:160]}"))
    else:
        out.append(_check("live tool call", False, "No connected source offers a READ tool for this account."))

    if roundtrip and prov.ready:
        r = agent.Run(actor_id, principal)
        q = ("What meetings did I have in the last 7 days?" if "calendar.meetings" in usable else
             "List my open pull requests." if "github.list_prs" in usable else "What can you access for me?")
        try:
            res = llm_loop.run(actor_id, q, principal, r, provider=prov, client=client)
            ok = bool(res.text) and bool(res.tools)
            out.append(_check("model round trip", ok, f"{res.iterations} model call(s), tools {res.tools or 'none'}, "
                              f"stop {res.stop_reasons[-1] if res.stop_reasons else '?'}", answer_preview=res.text[:240]))
        except llm_loop.ModelError as e:
            out.append(_check("model round trip", False, e.reason))
    elif roundtrip:
        out.append(_check("model round trip", False, "Skipped: no model is connected."))
    return {"ok": all(c["ok"] for c in out), "checks": out}


def render(rep: dict[str, Any]) -> str:
    lines = [f"**Live check: {'everything works' if rep['ok'] else 'something needs fixing'}**"]
    for c in rep["checks"]:
        lines.append(f"- {'✅' if c['ok'] else '❌'} **{c['check']}**: {c['detail']}")
        if c["check"] == "usable tools":
            for src, tools in sorted((c.get("by_source") or {}).items()):
                lines.append(f"  - {src}: {', '.join(tools)}")
        if c.get("answer_preview"):
            lines.append(f"  - Answer: {c['answer_preview']}")
    return "\n".join(lines)
