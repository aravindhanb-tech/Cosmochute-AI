"""Layer 1: one FastMCP server per app, generated from the tool registry (backend/aios/gate.py, the single source of truth).

  mcp_teams, mcp_calendar_mail, mcp_sharepoint, mcp_github, mcp_gitlab, mcp_waypoint

Each server exposes typed Python functions (signatures built from the strict Pydantic contracts in backend/aios/contracts),
and every call goes through gate.invoke, so policy (Cedar + relationships), WRITE staging (Inspect Diff -> Approve & Commit,
never approved over MCP), tracing and audit apply exactly as in chat and Code Mode.

Who is calling (fail-closed, CosmoIdentity middleware):
  streamable HTTP  the request's own `Authorization: Bearer <Cosmo session token>`
  STDIO            COSMO_MCP_TOKEN in the server process environment (the host app holds it; scripts never see it)
Calls from MCP clients are agent calls: READ runs; DRAFT / WRITE need the person's own request in Cosmo chat and are refused.

Run:  python -m backend.aios.mcp mcp_github              (STDIO)
      python -m backend.aios.mcp mcp_github --http 8711  (streamable HTTP on 127.0.0.1)
"""
from __future__ import annotations

import contextvars
import inspect
import os
from typing import Any, Optional

SERVERS: dict[str, tuple[str, ...]] = {
    "mcp_teams": ("teams.",),
    "mcp_calendar_mail": ("calendar.", "mail."),
    "mcp_sharepoint": ("sharepoint.", "index.", "documents."),
    "mcp_github": ("github.",),
    "mcp_gitlab": ("gitlab.",),
    "mcp_waypoint": ("waypoint.",),
}
_ACTOR: contextvars.ContextVar[str] = contextvars.ContextVar("cosmo_mcp_actor", default="")


class NotSignedIn(PermissionError):
    pass


def tools_for(server: str) -> list[str]:
    from backend.aios import gate

    prefixes = SERVERS[server]
    return sorted(n for n in gate.REGISTRY if n.startswith(prefixes))


def server_for(tool: str) -> str:
    return next((s for s, p in SERVERS.items() if tool.startswith(p)), "")


def resolve_actor(headers: dict[str, str] | None) -> str:
    """The signed-in person behind this MCP call, from a verified Cosmo token. No token -> refused."""
    from backend.connectors import ms_oauth
    from backend.core import auth_policy

    h = {k.lower(): v for k, v in (headers or {}).items()}
    if not h.get("authorization"):
        tok = os.getenv("COSMO_MCP_TOKEN", "").strip()
        if tok:
            h["authorization"] = f"Bearer {tok}"
    if not h.get("authorization", "").lower().startswith("bearer "):
        raise NotSignedIn("Sign in to Cosmo first: this MCP server needs your Cosmo session.")
    actor = auth_policy.resolve_actor_from_request(h, None)
    if not actor:
        raise NotSignedIn("Sign in to Cosmo first: this MCP server needs your Cosmo session.")
    ms_oauth.bind_request(h)                         # the person's own Microsoft session, if their token names one
    return actor


def call(tool: str, args: dict[str, Any], actor: str | None = None) -> dict[str, Any]:
    """One MCP tool call: strict argument contract, then the same gate every other door uses."""
    from backend.aios import contracts, gate, observability as obs, untrusted

    who = actor or _ACTOR.get()
    if not who:
        raise NotSignedIn("Sign in to Cosmo first: this MCP server needs your Cosmo session.")
    with obs.span(f"mcp.{server_for(tool)}.{tool}", obs.TOOL, mcp__server=server_for(tool), tool__name=tool):
        clean = contracts.validate_args(tool, args)
        out = gate.invoke(who, tool, clean, provenance=untrusted.MODEL)
        contracts.ToolResult.model_validate(out)
        return out


def _typed_function(tool: str):
    """A real Python function with a typed signature, so FastMCP publishes an exact input schema."""
    from backend.aios import contracts

    model = contracts.tool_input(tool)
    params, ann = [], {}
    for fname, f in model.model_fields.items():
        key = f.alias or fname
        typ = f.annotation
        default = inspect.Parameter.empty if f.is_required() else None
        if default is None and typ is not None and "Optional" not in str(typ):
            typ = Optional[typ]  # type: ignore[assignment]
        params.append(inspect.Parameter(fname, inspect.Parameter.KEYWORD_ONLY, default=default, annotation=typ))
        ann[fname] = typ
    alias = {fname: (f.alias or fname) for fname, f in model.model_fields.items()}

    def fn(**kwargs: Any) -> dict[str, Any]:
        args = {alias[k]: v for k, v in kwargs.items() if v is not None}
        return call(tool, args)

    fn.__name__ = tool.replace(".", "_")
    fn.__signature__ = inspect.Signature(params, return_annotation=dict)  # type: ignore[attr-defined]
    fn.__annotations__ = {**ann, "return": dict}
    return fn


def build(server: str) -> Any:
    """The FastMCP server for one app."""
    from fastmcp import FastMCP
    from fastmcp.server.middleware import Middleware

    from backend.aios import gate

    class CosmoIdentity(Middleware):
        """Fail-closed: every tool call runs as the verified person; no session, no call."""

        async def on_call_tool(self, context: Any, call_next: Any) -> Any:
            from fastmcp.server.dependencies import get_http_headers

            try:
                headers = get_http_headers(include={"authorization"}) or {}
            except Exception:
                headers = {}
            from fastmcp.exceptions import ToolError

            try:
                actor = resolve_actor(headers)
            except Exception as e:                      # fail-closed, with a plain reason (never a stack trace)
                raise ToolError(str(e) if isinstance(e, NotSignedIn) else "Sign in to Cosmo first: your session couldn't be verified.") from None
            token = _ACTOR.set(actor)
            try:
                return await call_next(context)
            finally:
                _ACTOR.reset(token)

    mcp = FastMCP(server, instructions=f"Cosmo {server.removeprefix('mcp_').replace('_', ' & ')} tools. Reads run as you; "
                                       "changes are only prepared, and you approve them in Cosmo.")
    mcp.add_middleware(CosmoIdentity())
    for name in tools_for(server):
        t = gate.REGISTRY[name]
        note = " Prepares the change for your review in Cosmo; it is not made until you approve it there." \
            if t.tier.value == "WRITE" else ""
        mcp.tool(_typed_function(name), name=name, description=f"{t.description}{note}",
                 annotations={"readOnlyHint": t.tier.value == "READ", "destructiveHint": False},
                 tags={t.tier.value.lower(), server})
    return mcp


def all_servers() -> dict[str, Any]:
    return {s: build(s) for s in SERVERS}


def stubs(server: str) -> str:
    """Typed Code Mode stubs (.d.ts) generated from the FastMCP server's own published tool schemas."""
    import asyncio

    from backend.aios import gate
    from backend.aios.codemode import sdk_generator

    listed = asyncio.run(build(server).list_tools())
    specs = []
    for t in listed:
        import dataclasses

        s = sdk_generator.spec_for(gate.REGISTRY[t.name])
        specs.append(dataclasses.replace(s, schema=_plain(dict(getattr(t, "parameters", None) or s.schema))))
    return f"// generated from FastMCP server {server}\n" + sdk_generator.typescript(specs)


def _plain(schema: dict[str, Any]) -> dict[str, Any]:
    """Optional fields arrive as anyOf [X, null]: show them as X (optionality is already the `required` list)."""
    props = {}
    for k, v in (schema.get("properties") or {}).items():
        v = dict(v)
        alts = [a for a in v.pop("anyOf", []) if a.get("type") != "null"]
        if alts:
            v = {**alts[0], **{x: y for x, y in v.items() if x in ("description", "enum")}}
        props[k] = v
    return {**schema, "properties": props}


def write_stubs(folder: str | None = None) -> list[str]:
    from pathlib import Path

    out = Path(folder or Path(__file__).resolve().parents[3] / "state" / "codemode" / "stubs")
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for s in SERVERS:
        p = out / f"{s}.d.ts"
        p.write_text(stubs(s), "utf-8")
        paths.append(str(p))
    return paths
