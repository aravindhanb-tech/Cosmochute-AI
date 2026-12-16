"""Map delegated Graph scopes to the read capabilities of the meetings/Teams skill (deterministic).

CLI:     python scope_check.py --json Calendars.Read Chat.Read
Runtime: run({"scopes": [...]}) -> {"ok", "capabilities", "missing"}
"""
import json
import sys

NEEDS = {
    "calendar": ["Calendars.Read", "Calendars.ReadBasic"],
    "chats": ["Chat.ReadBasic", "Chat.Read"],
    "chat_messages": ["Chat.Read"],
    "teams": ["Team.ReadBasic.All"],
    "channel_messages": ["ChannelMessage.Read.All"],
}


def run(ctx):
    granted = {str(s).lower() for s in ctx.get("scopes") or []}
    caps = {c: any(s.lower() in granted for s in need) for c, need in NEEDS.items()}
    return {"ok": True, "capabilities": caps, "missing": {c: NEEDS[c][0] for c, v in caps.items() if not v}}


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--json"]
    print(json.dumps(run({"scopes": args})))
