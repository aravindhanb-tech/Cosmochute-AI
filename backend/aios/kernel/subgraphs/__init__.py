"""Domain sub-graphs the supervisor hands a turn to."""

from __future__ import annotations

from backend.aios.kernel.subgraphs import git_engineering, m365_teams, sharepoint_rag, studio_builder, waypoint_ops

MODULES = {m.NAME: m for m in (m365_teams, sharepoint_rag, git_engineering, waypoint_ops, studio_builder)}

# the app a conversation is on (session_state.family) -> the sub-graph that serves it
FAMILY_DOMAIN = {"teams": "m365_teams", "calendar": "m365_teams", "documents": "sharepoint_rag", "github": "git_engineering",
                 "gitlab": "git_engineering", "waypoint": "waypoint_ops", "studio": "studio_builder"}


def domain_of_tool(tool: str) -> str:
    return next((n for n, m in MODULES.items() if any(tool.startswith(p) for p in m.TOOLS)), "")
