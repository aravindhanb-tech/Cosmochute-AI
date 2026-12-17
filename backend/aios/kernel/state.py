"""The state every agent in the kernel reads and writes, checkpointed per conversation."""

from __future__ import annotations

from typing import Any, TypedDict


class PendingAction(TypedDict, total=False):
    approval_id: str
    tool: str
    title: str
    status: str            # approval_required | committed | cancelled | blocked
    thread_id: str         # the review thread paused at interrupt()


class SharedGraphState(TypedDict, total=False):
    # who and where
    user_identity: dict[str, Any]          # principal label/audit id only, never tokens
    active_source: str                     # teams | calendar | documents | github | gitlab | waypoint | studio | ""
    domain: str                            # the sub-graph that answered this turn
    # what the conversation is about
    last_tool_payload: list[dict[str, Any]]   # the last turn's lookups: [{"tool", "args"}]
    active_entity_ids: list[str]           # "<kind>:<id>" of what the last answer was about (meeting:<Graph event id>, mr:12, ...)
    active_entities: list[dict[str, Any]]  # the same items with what a follow-up needs: kind, ref, event_id, title, organizer_email
    active_refs: dict[str, str]            # newest id per kind: event_id, chat_id, mr_iid, issue_iid, doc_id, waypoint_task_id, approval_id
    retrieved_documents: list[dict[str, Any]]  # documents actually read and cited (feeds Sources)
    studio_artifact_id: str
    pending_action: PendingAction
    context_tokens: int                    # size of this turn's Quartermaster packet (the packet itself is not stored)
    # this turn
    question: str
    scope: str
    turn_kind: str                         # continue | switch | fresh
    planned: list[dict[str, Any]]          # steps the supervisor fixed for this turn (continue / switch)
    reason: str
    response: dict[str, Any]


def empty() -> SharedGraphState:
    return SharedGraphState(user_identity={}, active_source="", domain="", last_tool_payload=[], active_entity_ids=[], active_entities=[], active_refs={},
                            retrieved_documents=[], studio_artifact_id="", pending_action={}, planned=[])
