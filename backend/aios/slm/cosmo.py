"""Cosmo Model: the OS-loop model.

One call per turn. The model observes the request, the Shared Session State and the recalled procedural
memory, and decides how the OS should act:

  chat      a short reply, zero tools (greetings and small talk never reach tools)
  live      live MCP tool calls (Teams, Calendar, GitHub, GitLab, WayPoint)
  rag       answer from released, indexed documents (hybrid RAG with validated citations)
  ontology  traverse the digital thread (requirements, change requests, PRs/MRs, documents)
  chain     several tool calls in order
  clarify   ask one short question

The model only *decides*. Deterministic Python does everything else: it checks the decision against
DECISION_SCHEMA, keeps only tools this person can actually use (capabilities from their own Entra / GitHub /
GitLab credentials), validates every argument against the tool's schema, allows DRAFT calls only when the
person's own words asked for them, never lets the model pick a WRITE tool (writes are staged from the
person's request and need a click on the Review and Approve card), executes the calls, verifies citations
and renders the answer. An invalid decision falls back to the deterministic planner.

Serving: our own fine-tuned small open-weight model on a local or VPC OpenAI-compatible / vLLM / Ollama
endpoint (runtime.py). Low confidence on non-restricted data may escalate to Bedrock (model_router.route_task);
restricted / export-controlled data never leaves the boundary.
"""

from __future__ import annotations

import json
from typing import Any

from backend.aios.slm import runtime, schema

MODES = ["chat", "live", "rag", "ontology", "chain", "clarify"]
MAX_CALLS = 4
DECISION_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["mode", "calls", "confidence"],
    "properties": {
        "mode": {"type": "string", "enum": MODES},
        "calls": {"type": "array", "maxItems": MAX_CALLS,
                  "items": {"type": "object", "additionalProperties": False, "required": ["tool", "args"],
                            "properties": {"tool": {"type": "string", "pattern": r"^[a-z0-9_]+\.[a-z0-9_]+$", "maxLength": 60},
                                           "args": {"type": "object"}}}},
        "reply": {"type": "string", "maxLength": 600},
        "focus_refs": {"type": "array", "maxItems": 6, "items": {"type": "string", "maxLength": 120}},
        "confidence": {"type": "number"},
    },
}
MODE_TOOLS = {"rag": {"index.answer", "sharepoint.brief"}, "ontology": {"ontology.impact", "waypoint.requirement"}}

SYSTEM = ("You are Cosmo Model, the decision step of a company operating system. Read the request, the session state "
          "(what this conversation is about: focus = what 'it/that/them' refer to) and recalled procedures. Decide ONE of: "
          "chat (no tools), live (tool calls), rag (released documents), ontology (digital thread), chain (several calls), "
          "clarify (one question). Follow-ups with no new target refer to the focus: use its refs as tool arguments. "
          "Only use tools from the list, with their argument names. Never answer from memory when a tool can check. "
          "Reply with JSON only: {\"mode\": ..., \"calls\": [{\"tool\": ..., \"args\": {...}}], \"reply\": ..., "
          "\"focus_refs\": [...], \"confidence\": 0..1}.\nTools:\n")


def catalog(principal: Any) -> dict[str, Any]:
    """READ and DRAFT tools this person can use right now (WRITE tools are never offered to the model)."""
    from backend.aios import capabilities, gate

    allowed = capabilities.usable_tools(principal)
    return {n: t for n, t in gate.REGISTRY.items() if n in allowed and t.tier.value in ("READ", "DRAFT")}


def _catalog_text(tools: dict[str, Any]) -> str:
    lines = []
    for n, t in sorted(tools.items()):
        args = ", ".join(f"{k}:{v.get('type')}" for k, v in (t.schema.get("properties") or {}).items())
        lines.append(f"- {n} ({t.tier.value}) {t.description[:140]} args({args})")
    return "\n".join(lines)


def system_prompt(tool_names: list[str] | None = None) -> str:
    """The exact system prompt for a tool set: the same text at training, at the promotion gate and at runtime."""
    from backend.aios import gate

    names = set(tool_names) if tool_names is not None else set(gate.REGISTRY)
    return SYSTEM + _catalog_text({n: t for n, t in gate.REGISTRY.items() if n in names and t.tier.value in ("READ", "DRAFT")
                                   and not n.startswith("test.")})


def validate(decision: Any, tools: dict[str, Any], q: str) -> tuple[dict[str, Any] | None, list[str]]:
    """Deterministic checks on a model decision. Returns (clean decision, problems)."""
    from backend.aios import agent, conversation

    if not isinstance(decision, dict):
        return None, ["not a JSON object"]
    errs = schema.errors(decision, DECISION_SCHEMA)
    if errs:
        return None, errs
    problems: list[str] = []
    calls = []
    for c in decision["calls"]:
        t = tools.get(c["tool"])
        if t is None:
            problems.append(f"{c['tool']} is not available")
            continue
        aerr = schema.errors(c["args"], {**t.schema, "additionalProperties": False}) if t.schema else []
        if aerr:
            problems.append(f"{c['tool']}: {'; '.join(aerr[:3])}")
            continue
        if t.tier.value == "DRAFT" and not agent.user_asked_for(c["tool"], q):
            problems.append(f"{c['tool']} drafts something you didn't ask for")
            continue
        calls.append(c)
    mode = decision["mode"]
    if mode in ("chat", "clarify") and calls:
        problems.append("chat and clarify use no tools")
        calls = []
    if mode == "chat" and conversation.classify(conversation.strip_greeting(q)) is None:
        problems.append("a real request can't be answered with small talk")
    if mode in ("live", "chain", "rag", "ontology") and not calls:
        problems.append("no usable tool call")
    if mode in MODE_TOOLS and calls and not any(c["tool"] in MODE_TOOLS[mode] for c in calls):
        problems.append(f"{mode} needs one of {sorted(MODE_TOOLS[mode])}")
    if problems:
        return None, problems
    return {**decision, "calls": calls}, []


def decide(q: str, state_view: dict[str, Any], memory_hint: str, principal: Any, data_class: str = "general") -> dict[str, Any] | None:
    """The model's validated decision for this turn, or None (deterministic planner decides instead).
    A low-confidence decision on non-restricted data comes back with escalate=True."""
    from backend.aios import model_router

    if not runtime.available():
        return None
    tools = catalog(principal)
    prompt = json.dumps({"request": q, "session_state": state_view, "procedural_memory": (memory_hint or "")[:700]},
                        ensure_ascii=False, default=str)
    try:
        r = runtime.complete(system_prompt(list(tools)), prompt, max_tokens=320, json_mode=True)
        raw = runtime.parse_json(r.text)
    except (runtime.SLMUnavailable, ValueError):
        return None
    clean, problems = validate(raw, tools, q)
    if clean is None:
        return {"invalid": True, "problems": problems[:5]}
    conf = float(r.confidence if r.confidence is not None else clean.get("confidence", 0.0))
    route = model_router.route_task("routing", data_class, conf)
    return {**clean, "confidence": conf, "source": "cosmo", "model": r.model, "ms": r.ms, "escalate": route.provider == "bedrock"}
