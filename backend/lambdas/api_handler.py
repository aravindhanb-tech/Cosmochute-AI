import json
from typing import Any

from backend.connectors import github_client, m365_client, mcp_server, ms_oauth, sharepoint_client, teams_client, waypoint, waypoint_client, workflow
from backend.core import actions, auth, auth_policy, automations, bedrock_reasoner, benchmarks, briefing, chats, document_inspector, dual_memory, memorable_engine, planner_harness, store, tools
from backend.core.config import get_config


def _resp(code: int, body: Any, ctype: str = "application/json") -> dict[str, Any]:
    raw = body if isinstance(body, str) else json.dumps(body)
    return {
        "statusCode": code,
        "headers": {"Content-Type": ctype, "Access-Control-Allow-Origin": "*"},
        "body": raw,
    }


def _redirect(location: str) -> dict[str, Any]:
    return {"statusCode": 302, "headers": {"Location": location, "Cache-Control": "no-store"}, "body": ""}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    store.ensure_initialized()
    bound = ms_oauth.bind_request(event.get("headers") or {})
    try:
        return _handle(event)
    finally:
        ms_oauth.unbind(bound)


def _handle(event: dict[str, Any]) -> dict[str, Any]:
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    path = event.get("rawPath", "/")
    headers = event.get("headers") or {}
    query = event.get("queryStringParameters") or {}
    raw_body_str = event.get("body") or ""
    raw_body = raw_body_str.encode("utf-8") if isinstance(raw_body_str, str) else b""
    body = json.loads(raw_body_str or "{}") if method == "POST" and raw_body_str else {}

    try:
        if method == "GET" and path == "/api/health":
            return _resp(200, {
                "ok": True,
                "runtime": "aws_lambda",
                "dev_mock_auth": get_config().dev_mock_auth,
                "connectors": get_config().connector_readiness(),
                "bedrock": bedrock_reasoner.gateway_status(),
            })
        if method == "GET" and path == "/api/connectors/status":
            return _resp(200, {
                "dev_mock_auth": get_config().dev_mock_auth,
                "connectors": get_config().connector_readiness(),
                "audit_chain_verified": store.verify_audit_chain()[0],
            })
        if method == "GET" and path == "/api/bedrock/status":
            return _resp(200, bedrock_reasoner.gateway_status())
        if method == "GET" and path == "/api/auth/microsoft/status":
            return _resp(200, ms_oauth.status())
        if method == "GET" and path == "/api/auth/microsoft/login":
            try:
                return _redirect(ms_oauth.build_login_redirect())
            except PermissionError as e:
                return _redirect(ms_oauth.error_redirect(str(e)))
        if method == "GET" and path == "/api/auth/callback":
            try:
                return _redirect(ms_oauth.handle_callback(query))
            except Exception as e:
                return _redirect(ms_oauth.error_redirect(str(e)))
        if method == "POST" and path == "/api/auth/microsoft/exchange":
            return _resp(200, ms_oauth.exchange_one_time_code(body.get("ms_code", "")))
        if method == "POST" and path == "/api/auth/microsoft/signout":
            return _resp(200, ms_oauth.sign_out_current())
        if method == "GET" and path == "/api/auth/roles":
            return _resp(200, auth.public_role_directory())
        if method == "POST" and path == "/webhooks/graph":
            code, ctype, out = sharepoint_client.handle_graph_webhook(query, raw_body)
            return _resp(code, out, ctype)
        if method == "POST" and path == "/webhooks/waypoint":
            return _resp(200, waypoint_client.handle_webhook(headers, raw_body))
        if method == "POST" and path == "/webhooks/github":
            return _resp(200, github_client.handle_webhook(headers, raw_body))
        if method == "POST" and path == "/webhooks/teams/actions":
            return _resp(200, teams_client.handle_action_callback(headers, body))

        actor_id = auth_policy.resolve_actor_from_request(headers, query.get("user") or body.get("user"))

        if method == "GET" and path in m365_client.API_GET:
            return _resp(200, m365_client.api_get(actor_id, path, query))
        if method == "GET" and path in github_client.API_GET:
            return _resp(200, github_client.api_get(actor_id, path, query))
        if method == "GET" and path == "/api/actions/catalog":
            return _resp(200, actions.catalog(actor_id))
        if method == "POST" and path == "/api/actions/preview":
            return _resp(200, actions.preview(actor_id, str(body.get("action", "")), body.get("params") or {}))
        if method == "POST" and path == "/api/actions/execute":
            return _resp(200, actions.execute(actor_id, str(body.get("confirm_token", ""))))
        if method == "POST" and path == "/api/github/pulls/check":
            return _resp(200, github_client.api_pr_check(actor_id, body))
        if method == "GET" and path == "/api/parameters":
            return _resp(200, store.list_tracked_parameters(store.user(actor_id)["groups"]))
        if method == "GET" and path == "/api/document/inspect":
            return _resp(200, document_inspector.inspect_source(actor_id, query["cite"]))
        if method == "GET" and path == "/api/tools":
            return _resp(200, tools.list_tools(actor_id))
        if method == "GET" and path == "/api/briefing":
            return _resp(200, briefing.build_morning_brief(actor_id))
        if method == "POST" and path == "/api/tools/connect":
            return _resp(200, tools.set_connection(actor_id, body["tool_id"], True))
        if method == "POST" and path == "/api/tools/disconnect":
            return _resp(200, tools.set_connection(actor_id, body["tool_id"], False))
        if method == "POST" and path == "/api/tools/add":
            return _resp(200, tools.add_custom_tool(actor_id, body["name"], body.get("subtitle", "Custom Integration"), body.get("description", ""), body.get("endpoint_url", ""), body.get("auth_mode", "account_sso")))
        if method == "POST" and path == "/api/tools/remove":
            return _resp(200, tools.remove_custom_tool(actor_id, body["tool_id"]))
        if method == "GET" and path == "/api/workflows":
            return _resp(200, automations.list_workflows(actor_id))
        if method == "POST" and path == "/api/workflows/save":
            return _resp(200, automations.save_workflow(actor_id, body))
        if method == "POST" and path == "/api/workflows/run":
            return _resp(200, automations.run_workflow(actor_id, body["workflow_id"]))
        if method == "POST" and path == "/api/workflows/delete":
            return _resp(200, automations.delete_workflow(actor_id, body["workflow_id"]))
        if method == "GET" and path == "/api/chats":
            return _resp(200, chats.list_sessions(actor_id))
        if method == "POST" and path == "/api/chats/create":
            return _resp(200, chats.create_session(actor_id, body.get("title", "New chat"), body.get("messages")))
        if method == "POST" and path == "/api/chats/update":
            return _resp(200, chats.update_session(actor_id, body["session_id"], body.get("title"), body.get("pinned"), body.get("messages")))
        if method == "POST" and path == "/api/chats/delete":
            return _resp(200, chats.delete_session(actor_id, body["session_id"]))
        if method == "POST" and path == "/api/chats/clear":
            return _resp(200, chats.clear_sessions(actor_id, body.get("range", "all")))
        if method == "POST" and path == "/api/chat":
            return _resp(200, planner_harness.run_ask_mode(actor_id, body.get("message", ""), attachments=body.get("attachments"), tool_scope=body.get("tool_scope", "all")))
        if method == "GET" and path == "/api/memory/dual":
            return _resp(200, dual_memory.dual_memory_snapshot(store.user(actor_id)["groups"]))
        if method == "GET" and path == "/api/memory/graph":
            return _resp(200, memorable_engine.graph_snapshot(store.user(actor_id)["groups"]))
        if method == "GET" and path == "/api/team/directory":
            return _resp(200, auth.public_role_directory())
        if method == "GET" and path == "/api/m365/doc":
            return _resp(200, workflow.read_word_content(actor_id, query["doc_id"], query.get("revision", "")))
        if method == "POST" and path == "/api/m365/doc/save":
            return _resp(200, workflow.save_word_document(
                actor_id,
                body["doc_id"],
                body["revision"],
                body.get("title", body["doc_id"]),
                body.get("body_text", ""),
                body.get("data_class", "general"),
                bool(body.get("route_approval", False)),
                body.get("mentioned_handles", []),
            ))
        if method == "GET" and path == "/api/memory/layers":
            return _resp(200, memorable_engine.four_layer_snapshot(store.user(actor_id)["groups"]))
        if method == "GET" and path == "/api/feedback/summary":
            return _resp(200, store.feedback_summary())
        if method == "POST" and path == "/api/feedback":
            return _resp(200, store.record_feedback(
                actor_id,
                body.get("question", ""),
                body.get("answer", ""),
                body["rating"],
                body.get("sources", []),
                body.get("data_mode", "Local model – internal data"),
            ))
        if method == "POST" and path == "/api/draft/send_for_approval":
            return _resp(200, planner_harness.send_draft_for_approval(
                actor_id,
                body["draft_id"],
                body.get("title", "Draft Change Request"),
                body["target"],
                body.get("summary", ""),
            ))
        if method == "POST" and path == "/v1/recall":
            res = memorable_engine.pre_prompt_hook_recall(
                body["query"],
                actor_id,
                store.user(actor_id)["groups"],
                int(body.get("max_pointer_tokens", 293)),
            )
            return _resp(200, {k: v for k, v in res.items() if k != "recall_obj"})
        if method == "POST" and path == "/v1/extract":
            grp = body.get("access_group", "general")
            safe_grp = grp if grp in store.user(actor_id)["groups"] else "general"
            return _resp(200, memorable_engine.session_end_hook_extract(
                prompt=body["prompt"],
                raw_calls=body.get("raw_calls", []),
                actor_id=actor_id,
                role_space=store.user(actor_id).get("team_space", "default"),
                result_ok=bool(body.get("result_ok", True)),
                access_group=safe_grp,
                harness_mode=body.get("harness_mode", "qm_gstack_loop"),
                pointer_tokens=int(body.get("pointer_tokens", 85)),
                cold_tokens_est=int(body.get("cold_tokens_est", 15593)),
                warm_tokens_used=int(body.get("warm_tokens_used", 293)),
                recovered_from_miss=bool(body.get("recovered_from_miss", False)),
                shared_from_role=body.get("shared_from_role", ""),
            ))
        if method == "POST" and path == "/api/calendar/book":
            return _resp(200, briefing.book_calendar_call(
                actor_id,
                body["title"],
                body.get("meeting_time", "Anytime Today · 20 min"),
                body.get("day_scope", "Today / All-Day"),
                body.get("organizer", ""),
                body.get("platform", "Microsoft Teams"),
                body.get("access_group", "general"),
            ))
        if method == "GET" and path == "/api/waypoint":
            grp = store.user(actor_id)["groups"]
            return _resp(200, {
                "projects": waypoint.list_projects(grp),
                "product_tree": waypoint.list_product_tree(grp),
                "requirements": waypoint.list_requirements(grp),
                "interfaces": waypoint.list_interfaces(grp),
                "milestones": waypoint.list_milestones(grp),
                "change_requests": waypoint.list_change_requests(grp),
                "allocations": waypoint.list_my_allocations(actor_id),
            })
        if method == "POST" and path == "/api/waypoint/inspect":
            return _resp(200, waypoint.inspect_change_request(actor_id, body["cr_id"]))
        if method == "POST" and path == "/api/waypoint/decide":
            return _resp(200, waypoint.decide_change_request(actor_id, body["cr_id"], body["action"], body.get("comment", "")))
        if method == "POST" and path == "/api/waypoint/crn":
            return _resp(200, waypoint.submit_crn(actor_id, body["requirement_id"], body.get("change_type", "deviation"), body.get("reason", ""), body.get("project_id", "")))
        if method == "POST" and path == "/api/waypoint/comment":
            return _resp(200, waypoint.add_requirement_comment(actor_id, body["requirement_id"], body.get("text", "")))
        if method == "POST" and path == "/api/decide":
            return _resp(200, workflow.decide(actor_id, body["id"], body["action"], body.get("comment", "")))
        if method == "POST" and path == "/api/benchmarks/run":
            return _resp(200, benchmarks.run_all_benchmarks())
        if method == "POST" and path == "/api/mcp":
            return _resp(200, mcp_server.handle_jsonrpc(body))
        return _resp(404, {"error": f"Route not found: {method} {path}"})
    except ms_oauth.MicrosoftNotConnected as e:
        return _resp(401, {"error": str(e), "connected": False, "session_expired": True})
    except PermissionError as e:
        return _resp(403, {"error": str(e)})
    except Exception as e:
        return _resp(400, {"error": str(e)})
