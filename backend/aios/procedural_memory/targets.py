"""Semantic step targets: a procedure step names WHAT it does ("calendar:meeting:list"), not the tool
that happened to do it. At replay the target is resolved against the live tool registry, first by
declared target and then by description similarity, so procedures survive tool renames and minor
schema changes. A target that no longer resolves is reported as a gap, never guessed.
"""

from __future__ import annotations

from typing import Any

# declared targets for the registry's tools (source:object:verb)
TARGETS = {
    "calendar.meetings": "calendar:meeting:list", "calendar.bookings": "calendar:booking:list",
    "teams.mentions": "teams:mention:list", "teams.messages": "teams:message:list", "teams.activity": "teams:activity:list",
    "teams.directory": "teams:channel:list", "access.scopes": "identity:permission:list",
    "sharepoint.brief": "documents:document:summarise", "index.answer": "documents:passage:answer",
    "github.list_prs": "github:pull_request:list", "github.list_issues": "github:issue:list",
    "github.pr_inspect": "github:pull_request:inspect", "github.diagnose": "github:issue:diagnose",
    "github.draft_fix_pr": "github:pull_request:draft", "github.merge_pr": "github:pull_request:merge",
    "waypoint.requirement": "waypoint:requirement:get", "waypoint.draft_cr": "waypoint:change_request:draft",
    "waypoint.approve_cr": "waypoint:change_request:approve", "ontology.impact": "ontology:impact:trace",
    "teams.prepare_card": "teams:message:draft", "teams.post_channel_update": "teams:message:post",
    "sharepoint.publish_revision": "documents:document:publish",
}


def target_of(tool_name: str) -> str:
    if tool_name in TARGETS:
        return TARGETS[tool_name]
    src, _, verb = tool_name.partition(".")
    return f"{src}:{verb or 'call'}:call"


def describe(tool_name: str) -> str:
    from backend.aios import gate

    t = gate.REGISTRY.get(tool_name)
    return t.description if t else ""


def resolve(step: dict[str, Any]) -> tuple[str | None, str]:
    """(tool name, how) for a stored step. how: declared | renamed | similar | gap."""
    from backend.aios import gate, index

    target, recorded = step.get("target", ""), step.get("tool", "")
    if recorded in gate.REGISTRY and target_of(recorded) == target:
        return recorded, "declared"
    for name in gate.REGISTRY:
        if target_of(name) == target:
            return name, "renamed"
    want = index.embed(f"{target.replace(':', ' ')} {step.get('describes', '')}")
    best, score = None, 0.0
    for name, tool in gate.REGISTRY.items():
        if tool.tier.value != step.get("tier"):
            continue
        s = sum(a * b for a, b in zip(want, index.embed(f"{target_of(name).replace(':', ' ')} {tool.description}")))
        if s > score:
            best, score = name, s
    return (best, "similar") if best and score >= 0.6 else (None, "gap")
