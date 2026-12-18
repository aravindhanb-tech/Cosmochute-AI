"""Layer 2: type-safe contracts for tools and agent nodes.

  * tool_input(name)   strict Pydantic v2 model built from the tool registry's JSON schema (unknown fields refused)
  * ToolResult         the one result shape every tool call returns (READ / DRAFT / WRITE staging)
  * PlannedStep, NodeIn, PlanOut, ActOut   what LangGraph sub-graph nodes read and write
  * Depends / inject   FastAPI-style dependency injection for node functions (principal, turn, tracer)
  * Entity / correlate deterministic entity correlation across apps (no model calls)
  * extract()          typed extraction with Pydantic AI, only when the semantic router has picked a model;
                       returns None on the deterministic path (no model, model calls off) so callers never depend on it
"""
from __future__ import annotations

import functools
import inspect
import re
from typing import Any, Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model, field_validator

TOOL_NAME = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$"
_JSON_TYPES: dict[str, Any] = {"string": str, "integer": int, "number": float, "boolean": bool, "array": list, "object": dict}
_MODELS: dict[str, type[BaseModel]] = {}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, validate_assignment=True)


# ---------------------------------------------------------------- tools

def _field_type(spec: dict[str, Any]) -> Any:
    t = spec.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "string")
    if spec.get("enum") and t in (None, "string"):
        return Literal[tuple(str(x) for x in spec["enum"])]  # type: ignore[misc]
    base = _JSON_TYPES.get(t or "string", str)
    if base is list:
        inner = _JSON_TYPES.get(((spec.get("items") or {}).get("type") or "string"), Any)
        return list[inner]  # type: ignore[valid-type]
    if base is dict:
        return dict[str, Any]
    return base


def tool_input(name: str) -> type[BaseModel]:
    """The strict input model of one registry tool (cached)."""
    if name in _MODELS:
        return _MODELS[name]
    from backend.aios import gate

    t = gate.REGISTRY.get(name)
    if t is None:
        raise KeyError(name)
    schema = t.schema or {}
    props: dict[str, Any] = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    fields: dict[str, Any] = {}
    for key, spec in props.items():
        typ = _field_type(spec or {})
        desc = (spec or {}).get("description") or None
        fields[_py(key)] = (typ, Field(..., alias=key, description=desc)) if key in required else \
            (Optional[typ], Field(None, alias=key, description=desc))
    model = create_model(_class_name(name), __base__=Strict, **fields)  # type: ignore[call-overload]
    model.model_config = ConfigDict(extra="forbid", populate_by_name=True, str_strip_whitespace=True)
    model.model_rebuild(force=True)
    _MODELS[name] = model
    return model


def _py(key: str) -> str:
    k = re.sub(r"\W", "_", key)
    return k + "_" if k in ("from", "in", "is", "def", "class", "return", "global") else k


def _class_name(tool: str) -> str:
    return "".join(p.capitalize() for p in re.split(r"[._]", tool)) + "Input"


def validate_args(name: str, args: dict[str, Any] | None) -> dict[str, Any]:
    """Validate tool arguments; returns them as the tool expects (original key names, unset fields dropped)."""
    m = tool_input(name).model_validate(dict(args or {}))
    return m.model_dump(by_alias=True, exclude_none=True)


class ToolResult(BaseModel):
    """The shape gate.invoke returns. Extra keys a tool adds stay allowed; the core is checked."""
    model_config = ConfigDict(extra="allow")
    tool: str = Field(pattern=TOOL_NAME)
    tier: Literal["READ", "DRAFT", "WRITE"]
    status: Literal["ok", "skipped", "drafted", "blocked", "approval_required", "denied"]
    principal: str = ""
    result: Optional[dict[str, Any]] = None
    skipped: Optional[str] = None
    approval: Optional[dict[str, Any]] = None


# ---------------------------------------------------------------- agent nodes

class PlannedStep(Strict):
    tool: str = Field(pattern=TOOL_NAME)
    args: dict[str, Any] = Field(default_factory=dict)
    why: str = ""

    @field_validator("tool")
    @classmethod
    def _known(cls, v: str) -> str:
        from backend.aios import gate

        if v not in gate.REGISTRY:
            raise ValueError(f"unknown tool {v}")
        return v


class NodeIn(BaseModel):
    """What a sub-graph node may read from the shared state (other keys pass through untouched)."""
    model_config = ConfigDict(extra="allow")
    question: str = ""
    scope: str = "all"
    turn_kind: Literal["fresh", "switch", "continue", "cross", ""] = ""
    planned: list[PlannedStep] = Field(default_factory=list)


class PlanOut(Strict):
    planned: list[PlannedStep]
    domain: str = Field(min_length=1)


class ActOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    response: dict[str, Any]


# ---------------------------------------------------------------- dependency injection (FastAPI style)

class Depends:
    def __init__(self, provider: Callable[[], Any]):
        self.provider = provider


def current_turn() -> dict[str, Any]:
    from backend.aios.kernel import runtime

    return runtime.current()


def current_principal() -> Any:
    return current_turn().get("principal")


def current_engine() -> Any:
    return current_turn().get("engine")


def inject(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Resolve parameters whose default is Depends(provider) at call time; the first argument (the state) is passed."""
    sig = inspect.signature(fn)
    deps = {n: p.default.provider for n, p in sig.parameters.items() if isinstance(p.default, Depends)}

    @functools.wraps(fn)
    def run(*a: Any, **k: Any) -> Any:
        for n, prov in deps.items():
            if n not in k:
                k[n] = prov()
        return fn(*a, **k)

    run.__signature__ = sig.replace(parameters=[p for p in sig.parameters.values() if p.name not in deps])  # type: ignore[attr-defined]
    return run


def node(in_model: type[BaseModel] = NodeIn, out_model: type[BaseModel] | None = None) -> Callable[..., Any]:
    """Validate a node's input state and its output update. A bad update is a programming error: it raises."""

    def wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
        inner = inject(fn)

        @functools.wraps(fn)
        def run(state: dict[str, Any], *a: Any, **k: Any) -> Any:
            in_model.model_validate(state)
            out = inner(state, *a, **k)
            if out_model is not None:
                out_model.model_validate(out)
            return out

        return run

    return wrap


# ---------------------------------------------------------------- entity correlation (deterministic)

class Entity(Strict):
    kind: str                      # issue, pr, requirement, change_request, meeting, document, message
    id: str
    label: str = ""
    source: str = ""
    url: str = ""
    refs: list[str] = Field(default_factory=list)


_REF = re.compile(r"\b(?:REQ|KR(?:-[A-Z]{2,6})?|CRN?|ICD|SPEC)-?\d{2,}\b|\b[A-Z]{2,6}-[A-Z]{2,6}-\d{2,}\b", re.I)


def refs_in(text: str) -> list[str]:
    return sorted({m.group(0).upper() for m in _REF.finditer(text or "")})


def correlate(entities: list[Entity]) -> dict[str, list[str]]:
    """Group entities from different apps that name the same requirement / item id. Pure function, no model."""
    groups: dict[str, list[str]] = {}
    for e in entities:
        for r in set(e.refs) | set(refs_in(f"{e.id} {e.label}")):
            groups.setdefault(r, [])
            key = f"{e.source}:{e.kind}:{e.id}"
            if key not in groups[r]:
                groups[r].append(key)
    return {k: v for k, v in sorted(groups.items()) if len({x.split(':')[0] for x in v}) >= 2 or len(v) >= 2}


# ---------------------------------------------------------------- typed extraction (only when a model is routed)

def extract(out_type: type[BaseModel], text: str, *, instructions: str = "", data_classes: tuple[str, ...] = ()) -> Optional[BaseModel]:
    """Pydantic AI typed extraction through the semantic router's choice. Restricted text only ever goes to a local
    model. Returns None when no language model is routed (deterministic path) or model calls are off."""
    from backend.aios import llm_loop
    from backend.aios.router import semantic_router

    if llm_loop.llm_off():
        return None
    d = semantic_router.route(text, task="extract", data_classes=list(data_classes))
    model = _pai_model(d)
    if model is None:
        return None
    from pydantic_ai import Agent

    from backend.aios import observability as obs

    llm_loop.guard_llm_call()
    with obs.span("llm.extract", obs.LLM, llm__provider=d.provider, llm__model=d.model_id, cosmo__data_level=d.level):
        agent = Agent(model, output_type=out_type, instructions=instructions or "Extract the fields exactly; leave unknown ones empty.")
        return agent.run_sync(text).output


def _pai_model(d: Any) -> Any:
    if d.provider == "bedrock" and d.model_id:
        from pydantic_ai.models.bedrock import BedrockConverseModel

        return BedrockConverseModel(d.model_id)
    if d.provider == "local" and d.endpoint not in ("", "built-in") and not d.model_id.startswith("cosmo-native"):
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.openai import OpenAIProvider

        return OpenAIChatModel(d.model_id, provider=OpenAIProvider(base_url=d.endpoint))
    return None                                        # built-in classifier or no model: deterministic path


__all__ = ["ActOut", "Depends", "Entity", "NodeIn", "PlanOut", "PlannedStep", "Strict", "ToolResult", "ValidationError",
           "correlate", "current_engine", "current_principal", "current_turn", "extract", "inject", "node", "refs_in",
           "tool_input", "validate_args"]
