"""Intent-first router for a chat turn.

Order (cheapest and safest first):
  1. conversation  greetings, thanks, "what can you do": a short reply, zero tools, zero Sources
  2. live          Teams / Calendar / GitHub / WayPoint lookups and actions: the agent loop (live tools),
                   with procedural memory recalled and injected every turn (replayed when it matches)
  3. clarify       an app is selected but nothing specific was asked: ask, never dump that app's data
  4. documents     knowledge questions: hybrid RAG over released, permitted documents with validated
                   citations; a clear "no released document covers this" instead of a guess
  5. legacy        uploads/attachments only (the attachment reader); when nothing is indexed for the caller,
                   document questions get a clear "nothing indexed yet" reply instead
Every response carries `route` so telemetry and the eval harness can see which path answered.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from backend.aios import agent, conversation, identity


NOTHING_INDEXED = ("I don't have any released documents indexed for your account yet, so I can't answer that from a "
                   "document without guessing. Say \"sync documents\" and I'll index the released SharePoint files you can "
                   "open, or ask me for a brief of a specific file by name.")


def _indexed_for(principal: Any) -> int:
    from backend.aios.db import conn

    ids = sorted(set(principal.ids))
    if not ids:
        return 0
    with conn() as c:
        return int(c.execute("select count(*) from aios_chunks c where c.release_status = 'released' and exists "
                             "(select 1 from json_each(c.acl) j where j.value in (%s))" % ",".join("?" * len(ids)), ids).fetchone()[0])


def document_answer(actor_id: str, q: str, scope: str) -> dict[str, Any] | None:
    """Hybrid-RAG answer, or None when nothing is indexed for this caller (the caller falls back)."""
    from backend.aios import chat
    from backend.aios.rag import answer as rag_answer

    t0 = time.perf_counter()
    principal = identity.resolve_principal(actor_id)
    if not _indexed_for(principal):
        return None
    sources = {"m365": ["sharepoint"], "waypoint": ["waypoint"]}.get(scope)
    r = rag_answer.answer(actor_id, principal, q, sources=sources)
    res = chat._resp(r["answer"], "Documents", t0, cards=r["cards"], mode="documents",
                     special=None if r["ok"] else "dont_know")
    res.update({"intent": "documents", "data_mode": "Released documents",
                "data_classes": sorted({c.data_class for c in r["citations"]}),
                "rag": {"candidates": r["hits"], "context_tokens": r["context_tokens"], "ms": r["ms"]}})
    if r["ok"]:
        res["tool_steps"] = [{"tool": "Documents", "label": "Searched released documents", "status": "ok",
                              "detail": f"{len(r['citations'])} passage{'s' if len(r['citations']) != 1 else ''} cited"}]
    return res


def handle(body: dict, present: Callable[[dict], dict], legacy: Callable[[dict, str, str], dict]) -> dict:
    from backend.core import planner_harness

    scope, clean_q = planner_harness._resolve_tool_scope(body.get("message", ""), body.get("tool_scope", "all"))
    q = conversation.strip_greeting(clean_q)
    tz = body.get("tz_offset_min")
    tz = int(tz) if isinstance(tz, (int, float)) and -840 <= tz <= 840 else None
    user = body["user"]

    def done(res: dict, route: str) -> dict:
        res = present(res) if route != "conversation" else res
        res["route"] = route
        if body.get("input_mode") == "voice":
            res["input_mode"] = "voice"
        if body.get("voice_reply"):
            from backend.aios.voice import speech_safety

            res["speech"] = speech_safety.speakable(res)
        return res

    if not body.get("attachments"):
        conv = conversation.respond(user, q, scope)
        if conv is not None:
            return done(conv, "conversation")
        handled = agent.run(user, q, scope, body.get("os_args"), tz_offset_min=tz,
                            input_mode="voice" if body.get("input_mode") == "voice" else "text")
        if handled is not None:
            return done(handled, handled.get("route") or "live")
        if scope in ("teams", "github", "waypoint"):
            return done(conversation.clarify(scope), "clarify")
    try:
        identity.resolve_principal(user)   # signed-in, allowed Entra account required (fail-closed)
    except identity.IdentityDenied as e:
        from backend.aios import chat

        return done(chat._resp(str(e), "Microsoft 365", time.perf_counter(), special="access_restricted", mode="fail_closed"),
                    "denied")
    if not body.get("attachments"):
        doc = document_answer(user, q, scope)
        if doc is None:   # nothing released is indexed for this account yet: say so, never improvise
            from backend.aios import chat
            from backend.core.store import record_unanswered_question

            record_unanswered_question(user, q, "nothing_indexed", "the assistant owner")
            doc = chat._resp(NOTHING_INDEXED, "Documents", time.perf_counter(), mode="documents", special="dont_know")
            doc["intent"] = "documents"
        return done(doc, "documents")
    return done(legacy(body, q, scope), "legacy")   # uploads: the attachment reader
