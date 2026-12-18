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

from backend.aios import agent, conversation, identity, normalize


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
    """One turn in the messaging-native protocol: validate the turn envelope (text, mic transcript, files, target
    language, Studio edits, agents acting for the person), answer, then attach the response envelope."""
    from backend.aios.protocol import envelope, personalize

    try:
        principal = identity.resolve_principal(body["user"])
    except identity.IdentityDenied:
        res = _handle(body, present, legacy)             # the normal path explains the missing sign-in
        res.pop("_ui_calls", None)
        return res
    try:
        env = envelope.parse(body, principal)
    except envelope.EnvelopeError as e:
        from backend.aios import chat

        res = chat._resp(str(e), "Cosmo", time.perf_counter(), mode="protocol")
        return envelope.respond({**res, "route": "conversation"}, None)
    if env.studio_artifact and env.studio_artifact.patch:
        res = _studio_edit(env, principal)                # a direct edit made in the Studio pane
    else:
        res = _handle(envelope.to_chat_body(env, body), present, legacy, studio_focus=(env.studio_artifact.artifact_id
                                                                                         if env.studio_artifact else ""))
    try:
        res = personalize.apply(res, principal, env.target_language)
    except Exception:
        logging.getLogger("cosmo.protocol").exception("personalization failed")
    res = envelope.respond(res, env)
    pending = (res.get("envelope") or {}).get("pending_approval")
    if pending:
        try:
            from backend.aios.protocol import events, ui_blocks

            events.publish(body["user"], ui_blocks.ApprovalPendingEvent(approval_id=pending["approval_id"], title=pending.get("title") or "",
                                                                        tool=pending.get("tool") or "", thread_id=env.thread_id or ""))
        except Exception:
            logging.getLogger("cosmo.protocol").exception("could not announce the pending approval")
    return res


def _studio_edit(env, principal) -> dict:
    from backend.aios import chat, studio

    ref = env.studio_artifact
    try:
        art = studio.patch(principal, ref.artifact_id, ref.patch, base_version=ref.base_version or None, author="human",
                           note=(env.text or "Edited in Studio")[:120])
        res = chat._resp(f"Saved version {art['version']} of “{art['title']}”.", "Studio", time.perf_counter(), mode="studio")
        res["studio_artifact"] = art
    except (studio.StudioError, PermissionError) as e:
        res = chat._resp(str(e), "Studio", time.perf_counter(), mode="studio")
    return {**res, "route": "conversation", "sources": [], "source_cards": []}


def _handle(body: dict, present: Callable[[dict], dict], legacy: Callable[[dict, str, str], dict], studio_focus: str = "") -> dict:
    from backend.aios import session_state
    from backend.aios.procedural_memory import scrub
    from backend.core import planner_harness

    scope, clean_q = planner_harness._resolve_tool_scope(body.get("message", ""), body.get("tool_scope", "all"))
    clean_q = normalize.clean(clean_q)              # chat-speak and common misspellings, before anything routes on it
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
    from backend.aios import agent as _agent_ctx

    _agent_ctx.ATTACHMENTS.set([])                  # files attached to this message only
    from backend.aios.ml import intent as _intent0

    _r0 = _intent0.route(clean_q) if clean_q.strip() and body.get("attachments") else None
    act_files = bool(_r0 is not None and _r0.confident and _r0.name in ("upload_file", "share_file", "send_message"))
    docs = [a for a in (body.get("attachments") or [])
            if act_files or str(a.get("name", "")).lower().endswith((".pdf", ".docx", ".xlsx"))]
    if docs and principal is not None:
        # PDFs / Word / Excel added in chat go to WayPoint, only after the user reviews and approves the upload
        from backend.aios import gate as _gate, untrusted as _untrusted, waypoint_docs

        staged, failed = [], []
        for a in docs:
            try:
                staged.append(waypoint_docs.stage(str(a["name"]), str(a.get("data") or ""), any_type=act_files))
            except Exception as e:
                failed.append(f"- **{a.get('name')}**: {str(e)[:200]}")
        from backend.aios import agent as _agent
        from backend.aios.ml import intent as _intent

        if staged and act_files:
            _agent.ATTACHMENTS.set(staged)     # "upload this and give B access" / "send this to B": the action planner takes them
            staged = []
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

    answered: list[dict] = []     # set once this turn has an answer, so a kernel failure never runs it twice

    def _packet():
        from backend.aios.kernel import runtime

        try:
            return runtime.current().get("packet")
        except (RuntimeError, ImportError):
            return None

    def done(res: dict, route: str, followup: bool = False) -> dict:
        if added_note:
            res["answer"] = added_note + ("\n\n" + res["answer"] if res.get("answer") else "")
        if upload_action and not res.get("os_action"):
            res["os_action"] = upload_action
        calls = res.pop("_calls", None) or []
        res["_ui_calls"] = list(calls)                  # for the response synthesizer (ui_blocks); removed before sending
        try:
            from backend.aios.kernel import runtime as _rt

            _rt.current()["calls"] = list(calls)        # what the tools returned, for sub-graphs that build on it (Studio)
        except (RuntimeError, ImportError):
            pass
        res = present(res) if route != "conversation" else res
        if (res.get("os_action") or {}).get("status") == "approval_required":
            from backend.aios import kernel

            if kernel.enabled():
                from backend.aios.kernel import review, runtime

                try:
                    pending = review.open_review(user, res["os_action"])
                    try:
                        runtime.current()["pending"] = pending
                    except RuntimeError:
                        pass
                except Exception:
                    logging.getLogger("cosmo.kernel").exception("could not open the review for a staged change")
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
        pkt = _packet()
        if (pkt and pkt.preferences.get("pref:answer_length") == "short" and route in ("live", "clarify") and not res.get("os_action")
                and len(res.get("answer") or "") > 700 and not str(res.get("answer", "")).startswith("**In short:**")):
            res["answer"] = agent.condense(res["answer"])          # they asked for short answers earlier
        if principal is not None and route != "denied":
            from backend.aios.memory import consolidator

            consolidator.after_turn(principal, clean_q, calls)    # off the request path; honours the memory switch
        answered.append(res)
        return res

    if added_note and len(re.findall(r"\w+", clean_q)) <= 4:
        return done({"type": "text", "special_state": None, "answer": "", "sources": [], "source_cards": [], "mode": "documents_added",
                     "tool_calls": 0, "tool_steps": [], "intent": "documents_added"}, "conversation")
    def _engine(planned: list[dict] | None = None, code_mode: bool = False) -> dict:
        """Answer this turn with the live tools. `planned`: steps the kernel's supervisor fixed (follow-up, switch or a
        question across sources). `code_mode`: run those steps as one sandboxed script first."""
        if answered:
            return answered[0]
        if planned:
            pre, cm = None, None
            if code_mode:
                from backend.aios import codemode

                if codemode.available():
                    cm = codemode.run_steps(user, principal, planned, question=q)
                    if cm.status in ("ok", "halted"):
                        # render from what the sandbox fetched: the steps it reached, nothing run twice
                        done_keys = [(c["tool"], c["args"]) for c in cm.calls]
                        planned = [x for x in planned if (x["tool"], dict(x.get("args") or {})) in done_keys]
                        pre = [{"tool": c["tool"], "args": c["args"], "out": c["out"]} for c in cm.calls]
            fixed = [agent.Step(x["tool"], dict(x.get("args") or {}), x.get("why") or "kernel") for x in planned]
            res = agent.run(user, q, scope, body.get("os_args"), tz_offset_min=tz, state=state, planned=fixed,
                            input_mode="voice" if body.get("input_mode") == "voice" else "text", precomputed=pre)
            if res is not None:
                if cm is not None and isinstance(res.get("agent_trace"), dict):
                    res["agent_trace"] = {**res["agent_trace"], "code_mode": {
                        "status": cm.status, "calls": len(cm.calls), "ms": cm.ms, "sdk_chars": cm.sdk_chars,
                        "raw_schema_chars": cm.raw_schema_chars, "condensed": cm.condensed}}
                return done(res, res.get("route") or "live", followup=True)
        return _open_turn()

    def _open_turn() -> dict:
        model_note = ""
        if not body.get("attachments") and principal is not None:
            from backend.aios import llm_loop
            from backend.aios.agent_skills import loader

            skill, _ = loader.invoked(clean_q)
            from backend.aios.router import semantic_router

            # which model may see this turn: restricted payloads only ever reach our own model
            hist = _history(body)
            route_choice = semantic_router.route("\n".join([h["text"] for h in hist] + [clean_q]), task="chat",
                                                 data_classes=[e.get("data_class", "") for e in state.get("entities") or []
                                                               if isinstance(e, dict)])
            prov = semantic_router.provider(route_choice)
            # the built-in model leaves small talk and explicit actions (drafts, approvals) to the exact handlers
            from backend.aios import work_intents

            explicit_action = prov.kind == "cosmo" and not skill and (bool(agent.plan(clean_q)[1])
                                                                      or conversation.respond(user, q, scope) is not None
                                                                      or bool(work_intents.which(clean_q))  # everyday work questions
                                                                      or (scope == "all" and not agent._NAMES_DOCS.search(clean_q)
                                                                          and bool(agent.semantic_steps(clean_q))))
            if (prov.ready and not explicit_action) or (skill and skill.name == "aios-live-debug"):
                try:
                    res = agent.run_model(user, clean_q, principal, state=state, history=_history(body), provider=prov, scope=scope,
                                          tz_offset_min=tz, input_mode="voice" if body.get("input_mode") == "voice" else "text",
                                          context_packet=_packet().text if _packet() else "")
                    if isinstance(res.get("agent_trace"), dict):
                        res["agent_trace"] = {**res["agent_trace"], "model_route": {
                            "level": route_choice.level, "provider": route_choice.provider, "tier": route_choice.tier,
                            "model": route_choice.model_id}}
                    if prov.kind == "cosmo" and res["route"] == "conversation" and not res.get("tool_calls") and not skill:
                        if session_state.is_followup(q, state):
                            return done(_clarify_followup(state), "clarify", followup=True)
                        if scope in ("teams", "github", "gitlab", "waypoint"):
                            return done(conversation.clarify(scope), "clarify")
                    return done(res, res["route"])
                except llm_loop.ModelError as e:
                    logging.getLogger("cosmo.llm").warning("model loop unavailable, using built-in planner: %s", e.reason)
                    model_note = f"Note: the AI model couldn't be used for this answer ({e.reason}). I answered with built-in lookups."
            # no model: by design. The agents, the semantic router and the local ML plan every turn (no note to show)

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

    from backend.aios import kernel

    if principal is not None and key and not body.get("attachments") and kernel.enabled():
        from backend.aios.kernel import supervisor

        try:
            return supervisor.run_turn(key, principal, q=q, scope=scope, chat_state=state, engine=_engine, studio_focus=studio_focus)
        except Exception:      # the kernel must never cost an answer: log it and answer directly
            logging.getLogger("cosmo.kernel").exception("kernel turn failed; answering directly")
            if answered:
                return answered[0]
    return _open_turn()
