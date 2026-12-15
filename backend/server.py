import base64
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from backend.connectors import gitflow, gitlab_client, mcp_server, ms_graph, ms_oauth, sharepoint_client, teams_client, waypoint, waypoint_client, workflow
from backend.core import auth, auth_policy, automations, bedrock_reasoner, benchmarks, briefing, chats, document_inspector, dual_memory, memorable_engine, planner_harness, policy_gate, store, tools
from backend.core.config import DOCS_DIR, ROOT_DIR, get_config


def _handle_chat(body: dict) -> dict:
    return planner_harness.run_ask_mode(
        body["user"],
        body.get("message", ""),
        use_llm=body.get("use_llm", True),
        attachments=body.get("attachments"),
        tool_scope=body.get("tool_scope", "all"),
    )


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


ROUTES_GET = {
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
        "webhooks": ["/webhooks/waypoint", "/webhooks/graph", "/webhooks/teams/actions", "/webhooks/gitlab"],
        "audit_chain_verified": store.verify_audit_chain()[0],
        "audit_entries": store.verify_audit_chain()[1],
    },
    "/api/bedrock/status": lambda q: bedrock_reasoner.gateway_status(),
    "/api/parameters": lambda q: store.list_tracked_parameters(store.user(q["user"])["groups"]),
    "/api/document/inspect": lambda q: document_inspector.inspect_source(q["user"], q["cite"]),
    "/api/auth/roles": lambda q: auth.public_role_directory(),
    "/api/team/directory": lambda q: auth.public_role_directory(),
    "/api/m365/doc": lambda q: workflow.read_word_content(q["user"], q["doc_id"], q.get("revision", "")),
    "/api/auth/verify": lambda q: {"valid": bool(auth.verify_token(q.get("token", ""))), "claims": auth.verify_token(q.get("token", ""))},
    "/api/chats": lambda q: chats.list_sessions(q["user"]),
    "/api/tools": lambda q: tools.list_tools(q["user"]),
    "/api/briefing": lambda q: briefing.build_morning_brief(q["user"]),
    "/api/workflows": lambda q: automations.list_workflows(q["user"]),
    "/api/users": lambda q: store.users(),
    "/api/approvals": lambda q: [
        r for r in workflow.all_requests() if r["data_class"] in store.user(q["user"])["groups"]
    ],
    "/api/pending": lambda q: workflow.pending_for(q["user"]),
    "/api/register": lambda q: [
        r for r in workflow.register() if r["access_group"] in store.user(q["user"])["groups"]
    ],
    "/api/events": lambda q: list(reversed(store.load("events", []))),
    "/api/mrs": lambda q: gitflow.list_mrs(),
    "/api/issues": lambda q: gitflow.list_issues(),
    "/api/repo": lambda q: {"files": gitflow.repo(), "codeowners": gitflow.CODEOWNERS},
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
    "/api/m365/me": lambda q: ms_oauth.me(q["user"]),
    "/api/m365/overview": lambda q: ms_oauth.workspace_overview(q["user"]),
    "/api/m365/sites": lambda q: ms_oauth.list_sharepoint_sites(q["user"], q.get("search", "*")),
    "/api/m365/files": lambda q: ms_oauth.list_site_files(q["user"], q.get("site_id", ""), q.get("drive_id", "")),
    "/api/m365/search": lambda q: ms_oauth.search_files(q["user"], q.get("q", "*")),
    "/api/m365/teams": lambda q: ms_oauth.list_joined_teams(q["user"]),
    "/api/m365/channels": lambda q: ms_oauth.list_team_channels(q["user"], q["team_id"]),
    "/api/m365/messages": lambda q: ms_oauth.list_channel_messages(q["user"], q["team_id"], q["channel_id"]),
    "/api/m365/events": lambda q: ms_oauth.upcoming_events(q["user"]),
}

ROUTES_POST = {
    "/api/auth/login": lambda b: auth.login(b["identifier"], b["passcode"]),
    "/api/auth/microsoft/exchange": lambda b: ms_oauth.exchange_one_time_code(b.get("ms_code", "")),
    "/api/auth/microsoft/signout": lambda b: ms_oauth.sign_out(b["user"]),
    "/api/auth/update_profile": lambda b: auth.update_profile(
        b["user"],
        display_name=b.get("display_name"),
        new_email=b.get("email"),
        current_password=b.get("current_password"),
        new_password=b.get("new_password"),
    ),
    "/api/chats/create": lambda b: chats.create_session(b["user"], b.get("title", "New chat"), b.get("messages")),
    "/api/chats/update": lambda b: chats.update_session(
        b["user"], b["session_id"], b.get("title"), b.get("pinned"), b.get("messages")
    ),
    "/api/chats/delete": lambda b: chats.delete_session(b["user"], b["session_id"]),
    "/api/chats/clear": lambda b: chats.clear_sessions(b["user"], b.get("range", "all")),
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
    "/api/teams/post": lambda b: ms_graph.post_teams_message(b["user"], b["message"], b.get("title")),
    "/api/feedback": lambda b: store.record_feedback(
        b["user"],
        b.get("question", ""),
        b.get("answer", ""),
        b["rating"],
        b.get("sources", []),
        b.get("data_mode", "Local model – internal data"),
    ),
    "/api/draft/send_for_approval": lambda b: planner_harness.send_draft_for_approval(
        b["user"],
        b["draft_id"],
        b.get("title", "Draft Change Request"),
        b.get("target", "REQ-089"),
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
        b.get("project_id", "PRJ-KR1"),
    ),
    "/api/waypoint/comment": lambda b: waypoint.add_requirement_comment(
        b["user"], b["requirement_id"], b.get("text", "")
    ),
    "/api/critic/trigger": lambda b: planner_harness.run_continuous_critic(
        actor_id=b.get("user", "role_3d_cad"),
        trigger_type=b.get("trigger_type", "cad_upload"),
        artifact_name=b.get("artifact", "Housing_v4.step"),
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
    "/api/mrs": lambda b: gitflow.create_mr(
        b["user"], b.get("branch", ""), b["title"], b.get("description", ""), b["changes"]
    ),
    "/api/mrs/approve": lambda b: gitflow.approve_mr(b["user"], b["id"]),
    "/api/mrs/merge": lambda b: gitflow.merge(b["user"], b["id"]),
    "/api/push_main": lambda b: gitflow.push_main(b["user"]),
    "/api/mcp": lambda b: mcp_server.handle_jsonrpc(b),
    "/api/reset": lambda b: store.reset() or {"ok": True},
}


_PUBLIC_GET = {"/api/auth/microsoft/status", "/api/health", "/api/connectors/status", "/api/bedrock/status", "/api/auth/roles", "/api/auth/verify", "/api/users", "/api/mcp/tools", "/api/benchmarks"}
_PUBLIC_POST = {"/api/auth/microsoft/exchange", "/api/auth/login", "/api/reset", "/api/mcp", "/api/benchmarks/run"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def _cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Gitlab-Token, X-WayPoint-Signature")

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
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            return self.send(200, {"service": "cosmochute-backend", "status": "ok"})
        if url.path.startswith("/file/"):
            return self._serve_file(url)
        if url.path == "/api/auth/microsoft/login":
            try:
                return self._redirect(ms_oauth.build_login_redirect())
            except PermissionError as e:
                return self._redirect(ms_oauth.error_redirect(str(e)))
        if url.path == "/api/auth/callback":
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                return self._redirect(ms_oauth.handle_callback(q))
            except Exception as e:
                return self._redirect(ms_oauth.error_redirect(str(e)))
        if url.path in ROUTES_GET:
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                if url.path not in _PUBLIC_GET:
                    q["user"] = auth_policy.resolve_actor_from_request(self.headers, q.get("user"))
            except PermissionError as e:
                return self.send(403, {"error": str(e).strip("'")})
            return self._run(ROUTES_GET[url.path], q)
        self.send(404, {"error": "not found"})

    def do_POST(self) -> None:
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
        if path == "/webhooks/gitlab":
            return self._run(lambda r: gitlab_client.handle_webhook(self.headers, r), raw)
        if path == "/webhooks/teams/actions":
            body = json.loads(raw or b"{}")
            return self._run(lambda b: teams_client.handle_action_callback(self.headers, b), body)

        if path not in ROUTES_POST:
            return self.send(404, {"error": "not found"})
        body = json.loads(raw or b"{}")
        try:
            if path not in _PUBLIC_POST and ("user" in body or not get_config().dev_mock_auth):
                body["user"] = auth_policy.resolve_actor_from_request(self.headers, body.get("user"))
        except PermissionError as e:
            return self.send(403, {"error": str(e).strip("'")})
        self._run(ROUTES_POST[path], body)

    def _run(self, fn, arg) -> None:
        try:
            self.send(200, fn(arg))
        except PermissionError as e:
            self.send(403, {"error": str(e).strip("'")})
        except (ValueError, KeyError) as e:
            self.send(400, {"error": str(e).strip("'")})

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
                briefing.ensure_automated_checks("role_systems_ai")
            except Exception:
                pass
            time.sleep(300)

    threading.Thread(target=_auto_agent_loop, daemon=True, name="cosmochute-auto-agent").start()
    print(f"Company AI Agentic OS API running at http://{host}:{port}  ({get_config().runtime_mode})")
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
