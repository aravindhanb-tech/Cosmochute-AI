import base64
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from backend.connectors import github_client, m365_client, mcp_server, ms_graph, ms_oauth, sharepoint_client, teams_client, waypoint, waypoint_client, workflow
from backend.core import actions, auth, auth_policy, automations, bedrock_reasoner, benchmarks, briefing, chats, document_inspector, dual_memory, memorable_engine, planner_harness, policy_gate, store, tools
from backend.core.config import DOCS_DIR, ROOT_DIR, get_config
from backend.aios import chat as aios_chat
from backend.aios import gate as aios_gate
from backend.aios import kernel as aios_kernel, index as aios_index, ontology as aios_ontology, identity as aios_identity, skills as aios_skills, agent as aios_agent, status as aios_status


def _aios_sync(body: dict) -> dict:
    principal = aios_identity.resolve_principal(body["user"])
    target = str(body.get("target", "all"))
    out = {}
    if target in ("all", "sharepoint"):
        out["sharepoint"] = aios_index.sync_sharepoint(body["user"], principal, str(body.get("query") or "*"))
    if target in ("all", "waypoint"):
        out["waypoint"] = aios_index.sync_waypoint(body["user"], principal)
    return out


_LIVE_APP_TOOLS = {"teams", "github", "calendar", "outlook"}
_LIVE_APP_CITES = ("teams:", "outlook:", "github:", "gh:", "calendar:", "chat:")
_INTERNAL_STEPS = {"permissions", "policy gate", "action gate", "aios_gate"}


def _is_document(card: dict) -> bool:
    """Only real documents are Sources: SharePoint/OneDrive files, specs, ICDs, WayPoint documents and requirements."""
    cite = str(card.get("cite") or "")
    kind = f"{card.get('tool_id') or ''} {card.get('kind') or ''} {card.get('tool_name') or ''}".lower()
    if cite.startswith(_LIVE_APP_CITES) or any(t in kind for t in ("teams", "github", "calendar", "outlook")):
        return False
    return bool(cite)


def _present(res: dict, *, documents_used: bool = True) -> dict:
    """Clean a chat response for the UI: document Sources only, no internal policy steps."""
    if not isinstance(res, dict):
        return res
    cards = [c for c in res.get("source_cards") or [] if _is_document(c)] if documents_used else []
    doc_cites = {c["cite"] for c in cards}
    res["source_cards"] = cards
    res["sources"] = [s for s in res.get("sources") or [] if s in doc_cites]
    res["tool_steps"] = [st for st in res.get("tool_steps") or []
                         if str(st.get("tool", "")).lower() not in _INTERNAL_STEPS and "role access" not in str(st.get("label", "")).lower()]
    return res


def _memory_status(user: str) -> dict:
    from backend.aios.procedural_memory import graph, ops, store as pm_store

    aios_identity.resolve_principal(user)            # signed-in, allowed account only
    return {"mode": pm_store.get_mode(), "savings": ops.savings_report(), "graph": graph.snapshot()}


def _memory_consent(user: str, mode: str) -> dict:
    from backend.aios.procedural_memory import store as pm_store

    principal = aios_identity.resolve_principal(user)
    return {"mode": pm_store.set_mode(mode, principal.audit_id)}


def _impact_feed(user: str) -> dict:
    principal = aios_identity.resolve_principal(user)
    return {"events": aios_ontology.change_feed(principal.ids)}


def _feedback(b: dict) -> dict:
    """Thumbs up/down on an answer. A thumbs-down also logs the question as unanswered (eval regression set)
    and, when a remembered procedure produced the answer, counts a failed run against that procedure."""
    from backend.aios.procedural_memory import store as pm_store

    principal = aios_identity.resolve_principal(b["user"])
    rating = str(b.get("rating", ""))
    res = store.record_feedback(b["user"], str(b.get("question", "")), str(b.get("answer", "")), rating,
                                [str(x) for x in (b.get("sources") or [])][:20], str(b.get("data_mode") or "")[:60])
    route, recall_id = str(b.get("route") or "")[:20], str(b.get("recall_id") or "")[:40]
    if rating == "down":
        store.record_unanswered_question(b["user"], str(b.get("question", "")), f"marked_unhelpful:{route or 'unknown'}",
                                         "the assistant owner")
        if recall_id:
            with pm_store.LOCK, pm_store.conn() as c:
                row = c.execute("select procedure_id, replayed from pm_recalls where recall_id = ? and actor_audit_id = ?",
                                (recall_id, principal.audit_id)).fetchone()
                if row and row["replayed"] and row["procedure_id"]:
                    c.execute("update pm_procedures set failed_runs = failed_runs + 1 where procedure_id = ?", (row["procedure_id"],))
                    c.execute("update pm_recalls set helped = 0, reason = reason || '; user marked unhelpful' where recall_id = ?",
                              (recall_id,))
                    c.commit()
    store.append_audit(principal.audit_id, "feedback", f"feedback:{rating}", res["id"], "ALLOW", f"route={route}")
    return res


def _screen(b: dict, key: str) -> str:
    """Inspect / approve of a real change must come from a click on the Review and Approve card. Chat and voice
    have no path here; requests without the card's on-screen confirmation are refused."""
    if b.get("confirmed_on_screen") is not True or b.get("via") != "review_card":
        raise aios_gate.GateDenied("Changes are only approved with a click on the Review and Approve card.")
    return str(b.get(key, ""))


def _session_alias(b: dict) -> dict:
    from backend.aios import session_state

    p = aios_identity.resolve_principal(b["user"])
    session_state.alias(p.audit_id, str(b.get("conversation_id") or ""), str(b.get("session_id") or ""))
    return {"ok": True}


def _diagnostics_live(q: dict) -> dict:
    from backend.aios.agent_skills import diagnostics

    p = aios_identity.resolve_principal(q["user"])
    return diagnostics.verify(q["user"], p, roundtrip=q.get("roundtrip", "1") != "0")


def _waypoint_signin(b: dict) -> dict:
    from backend.connectors import waypoint_session

    aios_identity.resolve_principal(b["user"])          # a signed-in Microsoft account is required first
    try:
        return {"ok": True, **waypoint_session.sign_in(b["user"], str(b.get("email") or ""), str(b.get("password") or ""))}
    except (ValueError, PermissionError, ConnectionError) as e:
        return {"ok": False, "connected": False, "error": str(e)}


def _studio(b: dict, op: str) -> dict:
    """Studio artifacts of the signed-in person only."""
    import base64 as _b64

    from backend.aios import studio

    p = aios_identity.resolve_principal(b["user"])
    aid = str(b.get("artifact_id") or "")
    try:
        if op == "list":
            return {"artifacts": studio.mine(p)}
        if op == "get":
            return studio.get(p, aid, int(b["version"]) if b.get("version") else None)
        if op == "diff":
            return {"changes": studio.version_diff(p, aid, int(b["from"]), int(b["to"]))}
        if op == "patch":
            return studio.patch(p, aid, list(b.get("patch") or []), base_version=int(b.get("base_version") or 0) or None,
                                author="human", note=str(b.get("note") or "Edited in Studio")[:120])
        if op == "export":
            name, mime, data = studio.export(p, aid, str(b.get("format") or "md"), int(b["version"]) if b.get("version") else None)
            return {"filename": name, "mime": mime, "data": _b64.b64encode(data).decode()}
        if op == "card":
            from backend.aios.protocol import teams_cards

            return {"card": teams_cards.studio_card(studio.get(p, aid))}
    except (studio.StudioError, ValueError, KeyError) as e:
        return {"error": str(e).strip("'")}
    return {"error": "unknown studio request"}


def _approval_card(b: dict) -> dict:
    """The Teams card for one of the signed-in person's staged changes."""
    from backend.aios import gate as _g
    from backend.aios.protocol import teams_cards

    p = aios_identity.resolve_principal(b["user"])
    row = _g._row(str(b.get("approval_id") or ""))
    if row["principal_oid"] != p.oid:
        raise PermissionError("That change belongs to someone else.")
    return {"card": teams_cards.approval_card(_g._public(row), p.oid, stage="review" if row["status"] == "staged" else "inspected"
                                              if row["status"] == "inspected" else "done", result=row["status"].title())}


def _documents_upload(b: dict) -> dict:
    """Stage a PDF / Word / Excel file for WayPoint. Nothing is uploaded until the user approves the returned card."""
    from backend.aios import gate as aios_gate, untrusted, waypoint_docs

    p = aios_identity.resolve_principal(b["user"])
    staged = waypoint_docs.stage(str(b.get("name") or ""), str(b.get("data") or ""))
    return aios_gate.invoke(b["user"], "waypoint.add_document", {"files": [staged], "project": str(b.get("project") or "")},
                            provenance=untrusted.USER_INTENT, principal=p)


def _documents_list(q: dict) -> dict:
    """The WayPoint documents this user can open (WayPoint is where documents are kept)."""
    from backend.aios import waypoint_docs

    aios_identity.resolve_principal(q["user"])
    try:
        docs = waypoint_docs.documents(q["user"])
    except waypoint_docs.NotConnected as e:
        return {"documents": [], "error": str(e)}
    keep = ("id", "project", "doc_number", "title", "revision", "status", "access", "filename", "size_bytes", "uploaded_at")
    return {"documents": [{k: d.get(k) for k in keep} for d in docs]}


def _inspect_with_summary(user: str, cite: str) -> dict:
    """The source viewer's payload plus a plain-code summary of the document (no AI model)."""
    from backend.aios import doc_summary

    return doc_summary.attach(document_inspector.inspect_source(user, cite))


def _live_notifications(q: dict) -> dict:
    from backend.aios import notifications as aios_notifications

    try:                                   # the browser's own UTC offset, so "today" is the person's day
        tz = max(-840, min(840, int(q.get("tz") or 0)))
    except (TypeError, ValueError):
        tz = 0
    return aios_notifications.live_feed(q["user"], refresh=q.get("refresh") == "1", tz_offset_min=tz)


def _voice_config(user: str) -> dict:
    from backend.aios.slm import runtime
    from backend.aios.voice import adapters

    aios_identity.resolve_principal(user)
    return {**adapters.config(), "internal_model": runtime.available()}


def _transcribe(b: dict) -> dict:
    from backend.aios.voice import adapters

    aios_identity.resolve_principal(b["user"])
    try:
        t = adapters.transcribe(str(b.get("audio", "")), str(b.get("mime", "audio/webm")))
    except adapters.VoiceUnavailable as e:
        return {"available": False, "reason": str(e)}
    return {"available": True, **t}


def _bus_dispatch(b: dict) -> dict:
    from backend.aios.slm import bus

    principal = aios_identity.resolve_principal(b["user"])
    env = b.get("envelope") or {}
    rep = bus.dispatch(b["user"], principal, env, str(b.get("question", "")))
    rep.pop("_out", None)
    return rep


def _announce_decision(user: str, out: dict) -> dict:
    """approval_committed on the person's live stream once Approve & Commit (or Dismiss) has finished."""
    try:
        from backend.aios.protocol import events, ui_blocks

        aid = str(out.get("approval_id") or (out.get("approval") or {}).get("approval_id") or "")
        st = str(out.get("status") or "")
        if aid and st in ("committed", "rejected", "failed"):
            events.publish(user, ui_blocks.ApprovalCommittedEvent(approval_id=aid, status=st, title=str(out.get("title") or "")))
    except Exception:
        import logging

        logging.getLogger("cosmo.api").exception("could not announce the approval decision")
    return out


def _legacy_chat(body: dict, q: str, scope: str) -> dict:
    return planner_harness.run_ask_mode(body["user"], q, use_llm=body.get("use_llm", True),
                                        attachments=body.get("attachments"), tool_scope=scope)


def _handle_chat(body: dict) -> dict:
    from backend.aios import router

    return router.handle(body, _present, _legacy_chat)


def _handle_upload(body: dict) -> dict:
    user_id = body["user"]
    filename = body["filename"]
    raw = base64.b64decode(body["data"])
    if filename.lower().endswith(".step") or filename.lower().endswith(".stp"):
        return planner_harness.run_continuous_critic(
            actor_id=user_id,
            trigger_type="cad_upload",
            artifact_name=filename,
            step_content=raw.decode("utf-8", errors="ignore"),
        )
    return workflow.submit(
        user_id,
        filename,
        raw,
        body["doc_id"],
        body["revision"],
        body["data_class"],
        body.get("title", ""),
    )


def _verify_session(token: str) -> dict:
    claims = auth.verify_token(token)
    if claims and claims.get("msid") and not ms_oauth.session_alive(claims["msid"]):
        claims = None
    return {"valid": bool(claims), "claims": claims}


def _ml_status(q: dict) -> dict:
    from backend.aios import crews, ml

    return {"ml": ml.status(), "crews": crews.CREWS}


ROUTES_GET = {
    "/api/ml/status": _ml_status,
    "/api/health": lambda q: {
        "ok": True,
        "runtime": get_config().runtime_mode,
        "dev_mock_auth": get_config().dev_mock_auth,
        "connectors": get_config().connector_readiness(),
        "llm_provider": bedrock_reasoner.active_llm_provider(),
        "bedrock": bedrock_reasoner.gateway_status(),
    },
    "/api/connectors/status": lambda q: {
        "dev_mock_auth": get_config().dev_mock_auth,
        "connectors": get_config().connector_readiness(),
        "webhooks": ["/webhooks/waypoint", "/webhooks/graph", "/webhooks/teams/actions", "/webhooks/github", "/webhooks/gitlab"],
        "audit_chain_verified": store.verify_audit_chain()[0],
        "audit_entries": store.verify_audit_chain()[1],
    },
    "/api/bedrock/status": lambda q: bedrock_reasoner.gateway_status(),
    "/api/parameters": lambda q: store.list_tracked_parameters(store.user(q["user"])["groups"]),
    "/api/document/inspect": lambda q: _inspect_with_summary(q["user"], q["cite"]),
    "/api/auth/roles": lambda q: auth.public_role_directory(),
    "/api/team/directory": lambda q: auth.public_role_directory(),
    "/api/m365/doc": lambda q: workflow.read_word_content(q["user"], q["doc_id"], q.get("revision", "")),
    "/api/auth/verify": lambda q: _verify_session(q.get("token", "")),
    "/api/chats": lambda q: chats.list_sessions(q["user"]),
    "/api/actions/catalog": lambda q: actions.catalog(q["user"]),
    "/api/tools": lambda q: tools.list_tools(q["user"]),
    "/api/briefing": lambda q: briefing.build_morning_brief(q["user"]),
    "/api/workflows": lambda q: automations.list_workflows(q["user"]),
    "/api/workflows/daily_ops_digest": lambda q: _daily_digest(q),
    "/api/users": lambda q: store.users(),
    "/api/approvals": lambda q: [
        r for r in workflow.all_requests() if r["data_class"] in store.user(q["user"])["groups"]
    ],
    "/api/pending": lambda q: workflow.pending_for(q["user"]),
    "/api/register": lambda q: [
        r for r in workflow.register() if r["access_group"] in store.user(q["user"])["groups"]
    ],
    "/api/events": lambda q: list(reversed(store.load("events", []))),
    "/api/waypoint": lambda q: {
        "projects": waypoint.list_projects(store.user(q["user"])["groups"]),
        "product_tree": waypoint.list_product_tree(store.user(q["user"])["groups"]),
        "requirements": waypoint.list_requirements(store.user(q["user"])["groups"]),
        "interfaces": waypoint.list_interfaces(store.user(q["user"])["groups"]),
        "milestones": waypoint.list_milestones(store.user(q["user"])["groups"]),
        "change_requests": waypoint.list_change_requests(store.user(q["user"])["groups"]),
        "allocations": waypoint.list_my_allocations(q["user"]),
    },
    "/api/teams": lambda q: ms_graph.list_teams_cards(
        store.user(q["user"])["groups"], store.user(q["user"]).get("team_space")
    ),
    "/api/teams/messages": lambda q: ms_graph.list_teams_messages(
        store.user(q["user"])["groups"], store.user(q["user"]).get("team_space")
    ),
    "/api/tool/history": lambda q: tools.get_tool_history(q["user"], q.get("tool_id")),
    "/api/notifications/seen": lambda q: {"seen_ids": store.get_seen_notification_ids(q["user"])},
    "/api/aios/notifications": lambda q: _live_notifications(q),
    "/api/aios/diagnostics/live": lambda q: _diagnostics_live(q),
    "/api/aios/documents": lambda q: _documents_list(q),
    "/api/waypoint/session": lambda q: __import__("backend.connectors.waypoint_session", fromlist=["x"]).status_for(q["user"]),
    "/api/memory/dual": lambda q: dual_memory.dual_memory_snapshot(store.user(q["user"])["groups"]),
    "/api/memory/graph": lambda q: memorable_engine.graph_snapshot(store.user(q["user"])["groups"]),
    "/api/memory/layers": lambda q: memorable_engine.four_layer_snapshot(store.user(q["user"])["groups"]),
    "/api/audit": lambda q: {
        "chain_verified": store.verify_audit_chain()[0],
        "total": store.verify_audit_chain()[1],
        "entries": store.audit_entries(80),
    },
    "/api/benchmarks": lambda q: benchmarks.latest_benchmarks(10),
    "/api/mcp/tools": lambda q: {"tools": mcp_server.MCP_TOOLS},
    "/api/feedback/summary": lambda q: store.feedback_summary(),
    "/api/auth/microsoft/status": lambda q: ms_oauth.status(),
    "/api/aios/catalog": lambda q: aios_gate.catalog(q["user"]),
    "/api/aios/tools/live": lambda q: aios_status.live(q["user"]),
    "/api/aios/memory": lambda q: _memory_status(q["user"]),
    "/api/aios/voice/config": lambda q: _voice_config(q["user"]),
    "/api/aios/impact/feed": lambda q: _impact_feed(q["user"]),
    "/api/aios/me": lambda q: aios_identity.resolve_principal(q["user"]).describe(),
    "/api/aios/approvals": lambda q: aios_gate.pending(q["user"]),
    "/api/aios/ontology": lambda q: aios_gate.invoke(q["user"], "ontology.impact", {"obj_id": q.get("obj_id", "")}, provenance="user_intent"),
    "/api/aios/ontology/stats": lambda q: (aios_identity.resolve_principal(q["user"]), aios_ontology.stats())[1],
    "/api/aios/index/stats": lambda q: (aios_identity.resolve_principal(q["user"]), aios_index.stats())[1],
    "/api/aios/skills": lambda q: (aios_identity.resolve_principal(q["user"]), aios_skills.list_skills())[1],
}

ROUTES_POST = {
    "/api/auth/microsoft/exchange": lambda b: ms_oauth.exchange_one_time_code(b.get("ms_code", "")),
    "/api/auth/microsoft/signout": lambda b: ms_oauth.sign_out_current(),
    "/api/chats/create": lambda b: chats.create_session(b["user"], b.get("title", "New chat"), b.get("messages")),
    "/api/aios/session/alias": lambda b: _session_alias(b),
    "/api/aios/documents/upload": lambda b: _documents_upload(b),
    "/api/waypoint/signin": lambda b: _waypoint_signin(b),
    "/api/waypoint/signout": lambda b: __import__("backend.connectors.waypoint_session", fromlist=["x"]).sign_out(b["user"]),
    "/api/chats/update": lambda b: chats.update_session(
        b["user"], b["session_id"], b.get("title"), b.get("pinned"), b.get("messages")
    ),
    "/api/chats/delete": lambda b: chats.delete_session(b["user"], b["session_id"]),
    "/api/chats/clear": lambda b: chats.clear_sessions(b["user"], b.get("range", "all")),
    "/api/notifications/seen": lambda b: {
        "ok": True,
        "seen_ids": store.mark_notifications_seen(b["user"], b.get("notif_ids") or []),
    },
    "/api/tools/connect": lambda b: tools.set_connection(b["user"], b["tool_id"], True),
    "/api/tools/disconnect": lambda b: tools.set_connection(b["user"], b["tool_id"], False),
    "/api/tools/add": lambda b: tools.add_custom_tool(
        b["user"],
        b["name"],
        b.get("subtitle", "Custom Integration"),
        b.get("description", ""),
        b.get("endpoint_url", ""),
        b.get("auth_mode", "account_sso"),
    ),
    "/api/tools/remove": lambda b: tools.remove_custom_tool(b["user"], b["tool_id"]),
    "/api/workflows/save": lambda b: automations.save_workflow(b["user"], b),
    "/api/workflows/run": lambda b: automations.run_workflow(b["user"], b["workflow_id"]),
    "/api/workflows/delete": lambda b: automations.delete_workflow(b["user"], b["workflow_id"]),
    "/api/feedback": lambda b: _feedback(b),
    "/api/draft/send_for_approval": lambda b: planner_harness.send_draft_for_approval(
        b["user"],
        b["draft_id"],
        b.get("title", "Draft Change Request"),
        b["target"],
        b.get("summary", ""),
    ),
    "/api/m365/doc/save": lambda b: workflow.save_word_document(
        b["user"],
        b["doc_id"],
        b["revision"],
        b.get("title", b["doc_id"]),
        b.get("body_text", ""),
        b.get("data_class", "general"),
        bool(b.get("route_approval", False)),
        b.get("mentioned_handles", []),
    ),
    "/api/calendar/book": lambda b: briefing.book_calendar_call(
        b["user"],
        b["title"],
        b.get("meeting_time", "Anytime Today · 20 min"),
        b.get("day_scope", "Today / All-Day"),
        b.get("organizer", ""),
        b.get("platform", "Microsoft Teams"),
        b.get("access_group", "general"),
    ),
    "/api/chat": _handle_chat,
    "/api/turn": lambda b: __import__("backend.aios.protocol.turn", fromlist=["x"]).handle(b, _handle_chat),
    "/api/upload": _handle_upload,
    "/api/approvals/inspect": lambda b: workflow.inspect_approval_diff(b["user"], b["id"]),
    "/api/decide": lambda b: workflow.decide(b["user"], b["id"], b["action"], b.get("comment", "")),
    "/api/waypoint/inspect": lambda b: waypoint.inspect_change_request(b["user"], b["cr_id"]),
    "/api/waypoint/decide": lambda b: waypoint.decide_change_request(
        b["user"], b["cr_id"], b["action"], b.get("comment", "")
    ),
    "/api/waypoint/crn": lambda b: waypoint.submit_crn(
        b["user"],
        b["requirement_id"],
        b.get("change_type", "deviation"),
        b.get("reason", ""),
        b.get("project_id", ""),
    ),
    "/api/waypoint/comment": lambda b: waypoint.add_requirement_comment(
        b["user"], b["requirement_id"], b.get("text", "")
    ),
    "/api/critic/trigger": lambda b: planner_harness.run_continuous_critic(
        actor_id=b["user"],
        trigger_type=b.get("trigger_type", "cad_upload"),
        artifact_name=b.get("artifact", ""),
        step_content=b.get("step_content"),
    ),
    "/api/memory/recall": lambda b: memorable_engine.cascade_recall(
        b["query"], store.user(b["user"])["groups"]
    ).__dict__,
    "/v1/recall": lambda b: {
        k: v
        for k, v in memorable_engine.pre_prompt_hook_recall(
            b["query"],
            b["user"],
            store.user(b["user"])["groups"],
            int(b.get("max_pointer_tokens", 293)),
        ).items()
        if k != "recall_obj"
    },
    "/v1/extract": lambda b: memorable_engine.session_end_hook_extract(
        prompt=b["prompt"],
        raw_calls=b.get("raw_calls", []),
        actor_id=b["user"],
        role_space=store.user(b["user"]).get("team_space", "default"),
        result_ok=bool(b.get("result_ok", True)),
        access_group=b.get("access_group", "general") if b.get("access_group", "general") in store.user(b["user"])["groups"] else "general",
        harness_mode=b.get("harness_mode", "qm_gstack_loop"),
        pointer_tokens=int(b.get("pointer_tokens", 85)),
        cold_tokens_est=int(b.get("cold_tokens_est", 15593)),
        warm_tokens_used=int(b.get("warm_tokens_used", 293)),
        recovered_from_miss=bool(b.get("recovered_from_miss", False)),
        shared_from_role=b.get("shared_from_role", ""),
    ),
    "/api/benchmarks/run": lambda b: benchmarks.run_all_benchmarks(),
    "/api/github/pulls/check": lambda b: github_client.api_pr_check(b["user"], b),
    "/api/actions/preview": lambda b: actions.preview(b["user"], str(b.get("action", "")), b.get("params") or {}),
    "/api/actions/execute": lambda b: actions.execute(b["user"], str(b.get("confirm_token", ""))),
    "/api/mcp": lambda b: mcp_server.handle_jsonrpc(b, actor_id=b["user"]),
    # ---- Company AI OS: READ/DRAFT/WRITE gate, two-step approvals, ontology, index, skills
    "/api/aios/invoke": lambda b: aios_gate.invoke(b["user"], str(b.get("tool", "")), b.get("args") or {}, provenance="user_intent"),
    "/api/aios/approvals/inspect": lambda b: aios_gate.inspect(b["user"], _screen(b, "approval_id")),
    "/api/aios/approvals/approve": lambda b: _announce_decision(b["user"], aios_kernel.approve(
        b["user"], _screen(b, "approval_id"), str(b.get("idem_key", "")), str(b.get("diff_hash", "")))),
    "/api/aios/approvals/reject": lambda b: _announce_decision(b["user"], aios_kernel.reject(b["user"], str(b.get("approval_id", "")))),
    "/api/aios/approvals/card": lambda b: _approval_card(b),
    "/api/aios/approvals/revise": lambda b: aios_gate.revise(b["user"], _screen(b, "approval_id"), dict(b.get("edits") or {})),
    "/api/studio/list": lambda b: _studio(b, "list"),
    "/api/studio/get": lambda b: _studio(b, "get"),
    "/api/studio/diff": lambda b: _studio(b, "diff"),
    "/api/studio/patch": lambda b: _studio(b, "patch"),
    "/api/studio/export": lambda b: _studio(b, "export"),
    "/api/studio/card": lambda b: _studio(b, "card"),
    "/api/aios/memory/consent": lambda b: _memory_consent(b["user"], str(b.get("mode", ""))),
    "/api/aios/voice/transcribe": lambda b: _transcribe(b),
    "/api/aios/bus/dispatch": lambda b: _bus_dispatch(b),
    "/api/aios/impact/check": lambda b: (aios_identity.resolve_principal(b["user"]), aios_ontology.background_check(b["user"]))[1],
    "/api/aios/index/sync": lambda b: _aios_sync(b),
    "/api/aios/skills/save": lambda b: aios_skills.save(b["user"], aios_identity.resolve_principal(b["user"]).oid, str(b.get("name", "")),
                                                        str(b.get("trigger", "")), b.get("steps") or [], int(b.get("ttl_days", 90))),
    "/api/reset": lambda b: store.reset() or {"ok": True},
}


_PUBLIC_GET = {"/api/auth/microsoft/status", "/api/health", "/api/connectors/status", "/api/bedrock/status", "/api/auth/roles", "/api/auth/verify", "/api/users", "/api/mcp/tools", "/api/benchmarks"}
_PUBLIC_POST = {"/api/auth/microsoft/exchange", "/api/auth/microsoft/signout", "/api/reset", "/api/benchmarks/run"}


for _gh_path in github_client.API_GET:
    ROUTES_GET[_gh_path] = (lambda p: (lambda q: github_client.api_get(q["user"], p, q)))(_gh_path)
ROUTES_GET["/api/gitlab/activity"] = lambda q: __import__("backend.connectors.gitlab_client", fromlist=["x"]).activity()
for _ms_path in m365_client.API_GET:
    ROUTES_GET[_ms_path] = (lambda p: (lambda q: m365_client.api_get(q["user"], p, q)))(_ms_path)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def _cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Hub-Signature-256, X-GitHub-Event, X-GitHub-Delivery, X-WayPoint-Signature, Last-Event-ID")

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def send(self, code: int, body: bytes | dict | list | str, ctype: str = "application/json") -> None:
        if isinstance(body, bytes):
            data = body
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self._cors_headers()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        bound = ms_oauth.bind_request(self.headers)
        try:
            self._do_get()
        finally:
            ms_oauth.unbind(bound)

    def do_POST(self) -> None:
        bound = ms_oauth.bind_request(self.headers)
        try:
            self._do_post()
        finally:
            ms_oauth.unbind(bound)

    def _do_get(self) -> None:
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            return self.send(200, {"service": "cosmochute-backend", "status": "ok"})
        if url.path.startswith("/file/"):
            return self._serve_file(url)
        if url.path in ("/.well-known/agent-card.json", "/.well-known/agent.json", "/.well-known/jwks.json"):
            # A2A: the signed Agent Card and the public keys that verify it (public by design, no user data)
            from backend.aios.protocol import a2a

            try:
                return self.send(200, a2a.jwks() if url.path.endswith("jwks.json") else a2a.card_json())
            except Exception as e:
                return self.send(503, {"error": f"agent card unavailable ({type(e).__name__})"})
        if url.path == "/api/auth/microsoft/login":
            rt = ""
            try:
                rt = (parse_qs(url.query).get("return_to") or [""])[0]
                return self._redirect(ms_oauth.build_login_redirect(rt))
            except PermissionError as e:
                return self._redirect(ms_oauth.error_redirect(str(e), ms_oauth.return_base(rt)))
        if url.path == "/api/auth/callback":
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                return self._redirect(ms_oauth.handle_callback(q))
            except Exception as e:
                return self._redirect(ms_oauth.error_redirect(str(e)))
        if url.path == "/api/stream":
            return self._stream(url)
        if url.path in ROUTES_GET:
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                if url.path not in _PUBLIC_GET:
                    q["user"] = auth_policy.resolve_actor_from_request(self.headers, q.get("user"))
            except ms_oauth.MicrosoftNotConnected as e:
                return self.send(401, {"error": str(e), "connected": False, "session_expired": True})
            except PermissionError as e:
                return self.send(403, {"error": str(e).strip("'")})
            return self._run(ROUTES_GET[url.path], q)
        self.send(404, {"error": "not found"})

    def _do_post(self) -> None:
        url = urlparse(self.path)
        path = url.path
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length > 0 else b""

        if path == "/webhooks/graph":
            try:
                code, ctype, payload = sharepoint_client.handle_graph_webhook(q, raw)
                return self.send(code, payload, ctype)
            except PermissionError as e:
                return self.send(403, {"error": str(e).strip("'")})
            except Exception as e:
                return self.send(400, {"error": str(e).strip("'")})
        if path == "/webhooks/waypoint":
            return self._run(lambda r: waypoint_client.handle_webhook(self.headers, r), raw)
        if path == "/webhooks/m365":
            # SharePoint / OneDrive change notifications: validationToken handshake, clientState checked (fail-closed),
            # each notification handled once; new ones start the spec change check for the signed-in people
            from backend.aios.triggers import events as triggers

            try:
                code, ctype, payload = sharepoint_client.handle_graph_webhook(q, raw)
            except PermissionError as e:
                return self.send(403, {"error": str(e).strip("'")})
            except Exception as e:
                return self.send(400, {"error": str(e).strip("'")})
            if ctype == "application/json" and isinstance(payload, dict):
                payload["spec_check"] = triggers.m365(payload.get("results") or [])
            return self.send(code, payload, ctype)
        if path == "/api/teams/message-action":
            # Teams message extension ("Track this"): Bot Framework-signed only; runs for the verified person only
            from backend.aios.protocol import teams_cards
            from backend.aios.triggers import events as triggers

            try:
                teams_cards.verify_bot_request(self.headers.get("Authorization", ""))
            except PermissionError as e:
                return self.send(401, {"error": str(e)})
            activity = json.loads(raw or b"{}")
            oid = str(((activity.get("from") or {}).get("aadObjectId")) or "")
            out = triggers.teams_message_action(activity, oid)
            out.pop("workflow", None)
            return self.send(200, out)
        if path == "/webhooks/github":
            return self._run(lambda r: github_client.handle_webhook(self.headers, r), raw)
        if path == "/webhooks/gitlab":
            from backend.aios import notifications as aios_notifications

            def _gitlab(r: bytes) -> dict:
                from backend.aios.triggers import events as triggers

                out = aios_notifications.from_gitlab_webhook(self.headers, r)     # verifies the secret first
                out["triage"] = triggers.gitlab(self.headers, json.loads(r.decode("utf-8") or "{}"))
                return out

            return self._run(_gitlab, raw)
        if path == "/a2a":
            # A2A JSON-RPC: only peers holding a grant we issued; scoped READ tools only; every call goes through the gate
            from backend.aios.protocol import a2a

            try:
                return self.send(200, a2a.handle_jsonrpc(json.loads(raw or b"{}"), dict(self.headers.items())))
            except ValueError:
                return self.send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
        if path == "/api/teams/invoke":
            # Teams Universal Actions: only Bot Framework-signed requests for our bot; the person is re-checked per change
            from backend.aios.protocol import teams_cards

            try:
                teams_cards.verify_bot_request(self.headers.get("Authorization", ""))
            except PermissionError as e:
                return self.send(401, {"error": str(e)})
            activity = json.loads(raw or b"{}")
            oid = str(((activity.get("from") or {}).get("aadObjectId")) or "")
            return self._run(lambda a: teams_cards.handle_invoke(a, oid), activity)
        if path == "/webhooks/teams/actions":
            body = json.loads(raw or b"{}")
            return self._run(lambda b: teams_client.handle_action_callback(self.headers, b), body)

        body = json.loads(raw or b"{}") if path in ROUTES_POST or path.startswith("/api/approvals/") else {}
        commit = re.fullmatch(r"/api/approvals/([A-Za-z0-9_-]{4,64})/commit", path)
        if commit:          # Approve & Commit by checkpoint id: same two-step check (idempotency key + diff hash)
            body = {**body, "approval_id": commit.group(1)}
            path = "/api/aios/approvals/approve"
        if path not in ROUTES_POST:
            return self.send(404, {"error": "not found"})
        try:
            if path not in _PUBLIC_POST and ("user" in body or path == "/api/mcp" or path.startswith("/api/aios/") or not get_config().dev_mock_auth):
                body["user"] = auth_policy.resolve_actor_from_request(self.headers, body.get("user"))
        except ms_oauth.MicrosoftNotConnected as e:
            return self.send(401, {"error": str(e), "connected": False, "session_expired": True})
        except PermissionError as e:
            return self.send(403, {"error": str(e).strip("'")})
        self._run(ROUTES_POST[path], body)

    def _stream(self, url) -> None:
        """GET /api/stream: Server-Sent Events for the signed-in person (approvals, alerts, turn progress)."""
        from backend.aios.protocol import events

        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            user = auth_policy.resolve_actor_from_request(self.headers, q.get("user"))
        except PermissionError as e:
            return self.send(403, {"error": str(e).strip("'")})
        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        try:
            for chunk in events.stream(user, self.headers.get("Last-Event-ID") or q.get("last_event_id"),
                                       alerts=q.get("alerts", "1") != "0"):
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass                                            # the client went away

    def _run(self, fn, arg) -> None:
        try:
            self.send(200, fn(arg))
        except ms_oauth.MicrosoftNotConnected as e:
            self.send(401, {"error": str(e), "connected": False, "session_expired": True})
        except PermissionError as e:
            self.send(403, {"error": str(e).strip("'")})
        except ms_oauth.GraphError as e:
            self.send(502, {"error": str(e)})
        except (ValueError, KeyError) as e:
            self.send(400, {"error": str(e).strip("'")})
        except github_client.GitHubNotConfigured as e:
            self.send(503, {"error": str(e)})
        except github_client.GitHubError as e:
            self.send(502, {"error": str(e)})
        except Exception as e:   # never a silent failure: full traceback in the server log, a clear message to the UI
            import logging

            logging.getLogger("cosmo.api").exception("unhandled error on %s", getattr(self, "path", "?").split("?")[0])
            self.send(500, {"error": f"Something went wrong on the server ({type(e).__name__}). The details are in the backend log."})

    def _serve_file(self, url) -> None:
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        rel = url.path[len("/file/"):]
        path = (ROOT_DIR / rel).resolve()
        if not str(path).startswith(str(DOCS_DIR.resolve())) or not path.exists():
            return self.send(404, {"error": "not found"})
        try:
            uid = auth_policy.resolve_actor_from_request(self.headers, q.get("user"))
        except PermissionError:
            uid = ""
        groups = store.user(uid)["groups"] if uid else []
        allowed = {r["file"] for r in workflow.register() if r["access_group"] in groups}
        allowed |= {r["file"] for r in workflow.all_requests() if r["data_class"] in groups}
        if rel not in allowed:
            return self.send(403, {"error": "You are not allowed to open this document"})
        ctype = "application/pdf" if path.suffix == ".pdf" else "application/octet-stream"
        self.send(200, path.read_bytes(), ctype)


def _daily_digest(q: dict) -> dict:
    """The morning brief on demand (the Teams Personal Tab and any client): blocks, Teams cards and text. Reads only."""
    from backend.aios import identity
    from backend.aios.triggers import scheduler

    off = str(q.get("tz_offset_min") or "")
    return scheduler.build(q["user"], identity.resolve_principal(q["user"]), int(off) if off.lstrip("-").isdigit() else None)


def main(host: str | None = None, port: int | None = None) -> None:
    import os
    import threading
    import time

    host = host or os.environ.get("HOST", "127.0.0.1")
    port = port or int(os.environ.get("PORT", "8010"))
    store.ensure_initialized()

    def _auto_agent_loop() -> None:
        time.sleep(3)
        while True:
            try:
                briefing.ensure_automated_checks(store.primary_role_id())
            except Exception:
                pass
            time.sleep(300)

    threading.Thread(target=_auto_agent_loop, daemon=True, name="cosmochute-auto-agent").start()
    print(f"Company AI Agentic OS API running at http://{host}:{port}  ({get_config().runtime_mode})")
    from backend.aios import notifications as aios_notifications

    aios_notifications.poller()
    from backend.aios.triggers import scheduler as _scheduler

    _scheduler.start()                            # the morning brief, only when COSMO_DIGEST_SCHEDULE is set
    import logging as _logging

    if not _logging.getLogger().handlers:
        _logging.basicConfig(level=_logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        from backend.aios.cosmo_native import policy as _router

        _router.ensure_trained_async()            # the trained tool router (no chat model): trains in seconds on first start
    except Exception:
        _logging.getLogger("cosmo.native").exception("could not start Cosmo model training")
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
