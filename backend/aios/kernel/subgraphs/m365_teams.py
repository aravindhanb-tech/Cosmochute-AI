"""Microsoft Teams and Calendar: chats, members, messages, @mentions, people, free/busy and meeting booking."""

from __future__ import annotations

from backend.aios.kernel.subgraphs import _domain

NAME = "m365_teams"
TOOLS = ("teams.", "calendar.", "people.",)


def build():
    return _domain.build(NAME, TOOLS)
