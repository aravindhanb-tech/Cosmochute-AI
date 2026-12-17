"""WayPoint: requirements, projects, change requests, verification status and WayPoint documents."""

from __future__ import annotations

from backend.aios.kernel.subgraphs import _domain

NAME = "waypoint_ops"
TOOLS = ("waypoint.",)


def build():
    return _domain.build(NAME, TOOLS, code_mode=True)
