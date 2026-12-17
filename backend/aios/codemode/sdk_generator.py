"""Typed SDK stubs for Code Mode, compiled from the connected tools (the same registry the MCP server lists).

Sub-agents see one compact TypeScript line per tool, grouped by connector, instead of raw JSON schemas:

    declare namespace git.github {
      listIssues(a?: { state?: string; days?: number; mine?: boolean; recent?: boolean }): Promise<Result>; // read · Open issues…
    }

Only tools the signed-in person can actually use are compiled, and a sub-agent gets only its own connectors.
New connectors (for example siemens.* or bambu.*) get a namespace of their own automatically.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

# tool prefix -> SDK namespace (connectors not listed here use their own prefix)
_NAMESPACE = {"teams": "ms.teams", "calendar": "ms.calendar", "people": "ms.people", "sharepoint": "docs.sharepoint",
              "index": "docs.index", "documents": "docs.files", "github": "git.github", "gitlab": "git.gitlab", "git": "git.local",
              "waypoint": "waypoint"}
_TS = {"string": "string", "integer": "number", "number": "number", "boolean": "boolean", "object": "Record<string, unknown>"}
_IDENT = re.compile(r"^[A-Za-z_$][\w$]*$")


@dataclass(frozen=True)
class ToolSpec:
    tool: str                     # registry name, e.g. github.list_issues
    namespace: str                # e.g. git.github
    fn: str                       # e.g. listIssues
    tier: str                     # READ | DRAFT | WRITE
    description: str
    schema: dict[str, Any] = field(default_factory=dict)

    @property
    def path(self) -> str:
        return f"{self.namespace}.{self.fn}"


def _camel(s: str) -> str:
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", s) if p]
    out = parts[0].lower() + "".join(p[:1].upper() + p[1:] for p in parts[1:]) if parts else "call"
    return out if _IDENT.match(out) else "call_" + re.sub(r"\W", "_", out)


def spec_for(tool: Any) -> ToolSpec:
    head, _, rest = tool.name.partition(".")
    ns = _NAMESPACE.get(head, re.sub(r"\W", "_", head))
    return ToolSpec(tool.name, ns, _camel(rest or head), tool.tier.value, tool.description, dict(tool.schema or {}))


def catalog(principal: Any = None, prefixes: Iterable[str] | None = None) -> list[ToolSpec]:
    """Tools this person can use (all registered tools when principal is None), limited to the given prefixes."""
    from backend.aios import capabilities, gate

    usable = capabilities.usable_tools(principal) if principal is not None else set(gate.REGISTRY)
    pre = tuple(prefixes or ())
    out = [spec_for(t) for n, t in sorted(gate.REGISTRY.items())
           if n in usable and (not pre or any(n.startswith(p) for p in pre)) and not n.startswith("test.")]
    return out


def _ts_type(s: dict[str, Any]) -> str:
    t = (s or {}).get("type")
    if t == "array":
        return f"{_ts_type((s or {}).get('items') or {'type': 'string'})}[]"
    if (s or {}).get("enum"):
        return " | ".join(json.dumps(v) for v in s["enum"])
    return _TS.get(str(t), "unknown")


def _args_type(schema: dict[str, Any]) -> tuple[str, bool]:
    props = (schema or {}).get("properties") or {}
    req = set((schema or {}).get("required") or [])
    if not props:
        return "{}", False
    fields = "; ".join(f"{k}{'' if k in req else '?'}: {_ts_type(v)}" for k, v in props.items() if _IDENT.match(k))
    return "{ " + fields + " }", bool(req)


def _blurb(spec: ToolSpec) -> str:
    kind = {"READ": "read", "DRAFT": "draft", "WRITE": "change · needs the person's approval, the script stops here"}[spec.tier]
    d = re.sub(r"\s+", " ", spec.description).strip()
    return f"{kind} · {d[:90] + ('…' if len(d) > 90 else '')}"


def typescript(specs: list[ToolSpec]) -> str:
    """Compact .d.ts stubs, one line per tool, grouped by namespace."""
    by_ns: dict[str, list[ToolSpec]] = {}
    for s in specs:
        by_ns.setdefault(s.namespace, []).append(s)
    lines = ["type Result = Record<string, unknown>;"]
    for ns in sorted(by_ns):
        lines.append(f"declare namespace {ns} {{")
        for s in by_ns[ns]:
            t, needed = _args_type(s.schema)
            lines.append(f"  function {s.fn}(a{'' if needed else '?'}: {t}): Promise<Result>; // {_blurb(s)}")
        lines.append("}")
    lines.append("declare function condense(v: unknown, items?: number): unknown; // trims lists and long text before returning")
    return "\n".join(lines)


def runtime_js(specs: list[ToolSpec]) -> str:
    """The sandbox side of the SDK: nested namespace objects whose functions send a call to the host."""
    tree: dict[str, Any] = {}
    for s in specs:
        node = tree
        for part in s.namespace.split("."):
            node = node.setdefault(part, {})
        node[s.fn] = s.tool

    def emit(node: dict[str, Any]) -> str:
        items = []
        for k, v in node.items():
            items.append(f"{json.dumps(k)}: " + (f"(a) => __call({json.dumps(v)}, a)" if isinstance(v, str) else emit(v)))
        return "{" + ", ".join(items) + "}"

    return "({" + ", ".join(f"{json.dumps(k)}: {emit(v)}" for k, v in tree.items()) + "})"


def prompt_block(specs: list[ToolSpec]) -> str:
    """What a sub-agent is shown: the stubs plus how to write a script."""
    return ("Write one TypeScript script body. Call the tools below with await, combine their results, and `return` a small "
            "object. Wrap big results in condense(). There is no network, file or environment access.\n\n" + typescript(specs))


def raw_schema_size(specs: list[ToolSpec]) -> int:
    """Size of the same tools as raw JSON schemas (what Code Mode avoids putting in every prompt)."""
    return len(json.dumps([{"name": s.tool, "description": s.description, "inputSchema": s.schema} for s in specs]))
