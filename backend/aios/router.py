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

import logging
import re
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


def _clarify_followup(state: dict) -> dict:
    from backend.aios import chat, session_state

    items = session_state.focus(state)[:5]
    names = "; ".join(f"“{e.get('title') or e['ref']}”" for e in items)
    text = (f"Which one do you mean: {names}? Say its name or “the first one”." if len(items) > 1 else
            f"Do you mean {names}? Tell me what you'd like to know about it." if items else "What would you like me to look into?")
    res = chat._resp(text, "Cosmo", time.perf_counter(), mode="clarify")
    res["intent"] = "clarify"
    return res


def _history(body: dict) -> list[dict[str, str]]:
    """Recent turns sent by the client: role + plain text only, bounded."""
    out = []
    for h in (body.get("history") or [])[-10:]:
        if isinstance(h, dict) and str(h.get("text") or "").strip():
            out.append({"role": "assistant" if h.get("role") in ("assistant", "bot") else "user", "text": str(h["text"])[:1500]})
    return out


def handle(body: dict, present: Callable[[dict], dict], legacy: Callable[[dict, str, str], dict]) -> dict:
    from backend.aios import session_state
    from backend.aios.procedural_memory import scrub
    from backend.core import planner_harness

    scope, clean_q = planner_harness._resolve_tool_scope(body.get("message", ""), body.get("tool_scope", "all"))
    q = conversation.strip_greeting(clean_q)
    tz = body.get("tz_offset_min")
    tz = int(tz) if isinstance(tz, (int, float)) and -840 <= tz <= 840 else None
    user = body["user"]
    try:
        principal = identity.resolve_principal(user)
    except identity.IdentityDenied:
        principal = None
    key = session_state.key_for(principal, body) if principal else ""
    state = session_state.load(key) if key else session_state.empty()
    draft = str(body.get("conversation_id") or "")
    if key and not state["entities"] and draft and draft != str(body.get("session_id") or ""):
        # a new chat's first turns ran under its draft id before the chat was saved: continue that context
        prior = session_state.load(session_state.key_for(principal, {"session_id": draft}))
        if prior["entities"]:
            state = prior

    added_note, upload_action = "", None
    docs = [a for a in (body.get("attachments") or []) if str(a.get("name", "")).lower().endswith((".pdf", ".docx", ".xlsx"))]
    if docs and principal is not None:
        # PDFs / Word / Excel added in chat go to WayPoint, only after the user reviews and approves the upload
        from backend.aios import gate as _gate, untrusted as _untrusted, waypoint_docs

        staged, failed = [], []
        for a in docs:
            try:
                staged.append(waypoint_docs.stage(str(a["name"]), str(a.get("data") or "")))
            except Exception as e:
                failed.append(f"- **{a.get('name')}**: {str(e)[:200]}")
        if staged:
            try:
                out = _gate.invoke(user, "waypoint.add_document", {"files": staged, "project": clean_q},
                                   provenance=_untrusted.USER_INTENT, principal=principal)
                upload_action = {"tool": out["tool"], "tier": out["tier"], "principal": out.get("principal", ""),
                                 "status": out["status"], "summary": "Add to WayPoint", "approval": out.get("approval"),
                                 "draft": None}
                appr = out.get("approval") or {}
                if out["status"] == "blocked":
                    added_note = f"I can't add this to WayPoint yet: {appr.get('blocked')}."
                else:
                    added_note = ("Ready to add to **WayPoint** — review and approve below. Nothing is uploaded until you "
                                  "approve, and the file is kept in WayPoint only. Once it's in, I can answer from it.")
            except Exception as e:
                logging.getLogger("cosmo.docs").exception("staging WayPoint upload failed")
                added_note = f"I couldn't prepare the WayPoint upload: {str(e)[:200]}"
        if failed:
            added_note = (added_note + "\n\n" if added_note else "") + "Not added:\n" + "\n".join(failed)
        body = {**body, "attachments": [a for a in body["attachments"] if a not in docs]}

    def done(res: dict, route: str, followup: bool = False) -> dict:
        if added_note:
            res["answer"] = added_note + ("\n\n" + res["answer"] if res.get("answer") else "")
        if upload_action and not res.get("os_action"):
            res["os_action"] = upload_action
        calls = res.pop("_calls", None) or []
        res = present(res) if route != "conversation" else res
        res["route"] = route
        if body.get("input_mode") == "voice":
            res["input_mode"] = "voice"
        if key and route not in ("conversation", "denied"):
            try:
                if route == "documents" and res.get("source_cards"):
                    calls = calls + [("documents", {}, {"citations": [{"cite": c["cite"], "title": c.get("title", "")}
                                                                      for c in res["source_cards"]]})]
                template = scrub.intent_template(q, {})
                view = session_state.compact(state)
                session_state.absorb(state, calls, template, route)
                session_state.save(key, principal.audit_id, state)
                trace = res.get("agent_trace") or {}
                decision = trace.get("decision") or {"mode": {"documents": "rag", "clarify": "clarify"}.get(route, "live"),
                                                     "calls": [{"tool": t, "args": a} for t, a, _ in calls if t != "documents"]}
                failed = any(st.get("status") in ("error", "denied") for st in trace.get("steps") or [])
                session_state.record_turn(key, principal.audit_id, template, view, decision, route,
                                          exit_code=1 if failed else (2 if res.get("special_state") == "dont_know" else 0),
                                          citations_ok=True, followup=bool(trace.get("followup") or followup))
            except Exception:   # state bookkeeping must never break an answer, but it is logged
                logging.getLogger("cosmo.state").exception("session state update failed")
        return res

    if added_note and len(re.findall(r"\w+", clean_q)) <= 4:
        return done({"type": "text", "special_state": None, "answer": "", "sources": [], "source_cards": [], "mode": "documents_added",
                     "tool_calls": 0, "tool_steps": [], "intent": "documents_added"}, "conversation")
    model_note = ""
    if not body.get("attachments") and principal is not None:
        from backend.aios import llm_loop
        from backend.aios.agent_skills import loader

        skill, _ = loader.invoked(clean_q)
        prov = llm_loop.provider_for("general")
        # the built-in model leaves small talk and explicit actions (drafts, approvals) to the exact handlers
        explicit_action = prov.kind == "cosmo" and not skill and (bool(agent.plan(clean_q)[1])
                                                                  or conversation.respond(user, q, scope) is not None)
        if (prov.ready and not explicit_action) or (skill and skill.name == "aios-live-debug"):
            try:
                res = agent.run_model(user, clean_q, principal, state=state, history=_history(body), provider=prov, scope=scope,
                                      tz_offset_min=tz, input_mode="voice" if body.get("input_mode") == "voice" else "text")
                if prov.kind == "cosmo" and res["route"] == "conversation" and not res.get("tool_calls") and not skill:
                    if session_state.is_followup(q, state):
                        return done(_clarify_followup(state), "clarify", followup=True)
                    if scope in ("teams", "github", "gitlab", "waypoint"):
                        return done(conversation.clarify(scope), "clarify")
                return done(res, res["route"])
            except llm_loop.ModelError as e:
                logging.getLogger("cosmo.llm").warning("model loop unavailable, using built-in planner: %s", e.reason)
                model_note = f"Note: the AI model couldn't be used for this answer ({e.reason}). I answered with built-in lookups."
        else:
            model_note = ("Note: No AI model is connected, so I can only handle requests I recognise. Type /aios-live-debug "
                          "to see what's missing.")

    def noted(res: dict) -> dict:
        if model_note and res.get("route") not in ("conversation",) and model_note not in str(res.get("answer", "")):
            if res.get("special_state") == "dont_know" or res.get("route") in ("documents", "clarify") or "couldn't be used" in model_note:
                res["answer"] = f"{res.get('answer', '')}\n\n{model_note}".strip()
        return res

    if not body.get("attachments"):
        conv = conversation.respond(user, q, scope)
        if conv is not None:
            return done(conv, "conversation")
        handled = agent.run(user, q, scope, body.get("os_args"), tz_offset_min=tz,
                            input_mode="voice" if body.get("input_mode") == "voice" else "text", state=state)
        if handled is not None:
            return done(noted(handled), handled.get("route") or "live")
        if session_state.is_followup(q, state):
            return done(noted(_clarify_followup(state)), "clarify", followup=True)   # never misroute a follow-up to documents
        if scope in ("teams", "github", "gitlab", "waypoint"):
            return done(conversation.clarify(scope), "clarify")
    if principal is None:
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
        doc["route"] = "documents"
        return done(noted(doc), "documents")
    return done(legacy(body, q, scope), "legacy")   # uploads: the attachment reader
