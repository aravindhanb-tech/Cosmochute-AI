"""SpaceX-Pattern Decoupled Microsoft Graph (SharePoint/Teams OAuth) Connector Lambda."""
from typing import Any

from backend.connectors import ms_graph
from backend.core import document_inspector, policy_gate, store


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    store.ensure_initialized()
    actor_id = event["actor_id"]
    op = event.get("operation", "teams_cards")
    ident = policy_gate.authorize(actor_id, f"ms_graph:{op}", event.get("cite", "sharepoint"))
    if op == "inspect_document":
        return document_inspector.inspect_source(actor_id, event["cite"])
    return {"cards": ms_graph.list_teams_cards(ident.groups, ident.team_space)}
