import json
import re
import uuid
from typing import Any

from backend.connectors import github_client, ms_graph, waypoint, workflow
from backend.core.config import get_config
from backend.core.store import append_audit, emit, get_db, load, now, user

TOOL_CATALOG: list[dict[str, Any]] = [
    {
        "tool_id": "m365",
        "name": "Microsoft 365 (SharePoint)",
        "subtitle": "SharePoint Documents & Approvals",
        "description": "Read released specifications, compare PDF/Word revisions, upload drafts, and review sign-offs via your Microsoft account.",
        "scopes": ["User.Read", "Sites.Read.All", "Files.Read.All", "Sites.Selected"],
        "options": ["Calendar & Meetings", "Word Editor", "Document Library", "Pending Approvals", "Upload Draft"],
        "builtin": True,
    },
    {
        "tool_id": "teams",
        "name": "Microsoft Teams",
        "subtitle": "Team Space Channels & Cards",
        "description": "View team channel cards, engineering alerts, and post updates scoped to your Team Space.",
        "scopes": ["ChannelMessage.Read.All", "TeamsActivity.Send", "Chat.ReadWrite"],
        "options": ["Channel Cards", "Meeting Alerts", "Post Update", "1-Click Decisions"],
        "builtin": True,
    },
    {
        "tool_id": "waypoint",
        "name": "WayPoint",
        "subtitle": "Product Tree, Requirements, Interfaces & CRNs",
        "description": "Inspect hardware Product Tree (L-1 to L6), read-only requirements, ICDs, allocations, and Deviation/Waiver CRNs.",
        "scopes": ["Projects.Read", "Requirements.Read", "Interfaces.Read", "CRN.Create"],
        "options": ["Product Tree", "Requirements", "Interfaces (ICDs)", "CRNs & Allocations"],
        "builtin": True,
    },
    {
        "tool_id": "gitlab",
        "name": "GitLab",
        "subtitle": "Merge requests, issues and pipelines",
        "description": "Live merge requests, issues and CI pipelines in the connected GitLab project, with your own GitLab access.",
        "scopes": ["read_api"],
        "options": ["Merge requests", "Issues", "Pipelines"],
        "builtin": True,
    },
]


def _live_summary(tool_id: str, actor: dict[str, Any], custom_meta: dict[str, Any] | None = None) -> dict[str, Any]:
    groups = actor["groups"]
    if tool_id == "m365":
        reg = [r for r in workflow.register() if r["access_group"] in groups]
        pending = workflow.pending_for(actor["user_id"])
        return {"released_docs": len([r for r in reg if r["status"] == "Released"]), "pending_approvals": len(pending)}
    if tool_id == "teams":
        cards = ms_graph.list_teams_cards(groups, actor.get("team_space"))
        return {"channel_cards": len(cards), "team_space": actor.get("team_space_label", actor.get("team_space"))}
    if tool_id == "waypoint":
        nodes = waypoint.list_product_tree(groups)
        reqs = waypoint.list_requirements(groups)
        crs = waypoint.list_change_requests(groups)
        return {
            "product_nodes": len(nodes),
            "requirements": len(reqs),
            "pending_crs": len([c for c in crs if c["status"] in ("Pre-Staged", "Submitted")]),
        }
    if tool_id == "gitlab":
        from backend.connectors import gitlab_client

        if not gitlab_client.configured():
            return {"configured": False}
        try:
            return {"configured": True, "project": gitlab_client.project(),
                    "open_mrs": len(gitlab_client.list_merge_requests("opened", 50)["items"]),
                    "open_issues": len(gitlab_client.list_issues("opened", 50)["items"])}
        except Exception as e:
            return {"configured": True, "error": type(e).__name__}
    if tool_id == "github":
        if "engineering" not in groups or not github_client.configured():
            return {"repo": get_config().github_repo or None, "configured": github_client.configured()}
        pulls = github_client.list_pulls("open", 50)
        issues = github_client.list_issues("open", 50)
        return {
            "repo": pulls.get("repo"),
            "open_pulls": len(pulls.get("items", [])),
            "open_issues": len(issues.get("items", [])),
            "error": pulls.get("error") or issues.get("error"),
        }
    if custom_meta:
        return {"endpoint": custom_meta.get("endpoint_url") or "Account SSO", "auth_mode": custom_meta.get("auth_mode", "account_sso")}
    return {}


def _all_tool_definitions(user_id: str) -> list[dict[str, Any]]:
    with get_db() as conn:
        custom_rows = conn.execute(
            "select * from custom_tools where owner_id = 'shared' or owner_id = ? order by created_at asc",
            (user_id,),
        ).fetchall()
    customs = [
        {
            "tool_id": r["tool_id"],
            "name": r["name"],
            "subtitle": r["subtitle"],
            "description": r["description"],
            "endpoint_url": r["endpoint_url"],
            "auth_mode": r["auth_mode"],
            "scopes": json.loads(r["scopes_json"]),
            "builtin": False,
        }
        for r in custom_rows
    ]
    return [*TOOL_CATALOG, *customs]


def ensure_default_connections(user_id: str) -> None:
    """Auto-connect company tools on sign-in using the user's verified login account credentials."""
    actor = user(user_id)
    # Never persist an account address: the signed-in Microsoft identity lives only in the sealed session.
    email = actor["user_id"]
    entra_role = actor.get("entra_role", actor["role"])
    ts = now()
    with get_db() as conn:
        existing_ids = {
            r["tool_id"]
            for r in conn.execute("select tool_id from tool_connections where user_id = ?", (user_id,)).fetchall()
        }
        for item in TOOL_CATALOG:
            if item["tool_id"] not in existing_ids:
                conn.execute(
                    """insert or ignore into tool_connections
                       (user_id, tool_id, connected, account_email, entra_role, scopes_json, connected_at)
                       values (?, ?, 1, ?, ?, ?, ?)""",
                    (user_id, item["tool_id"], email, entra_role, json.dumps(item["scopes"]), ts),
                )
        # Built-in company tools stay linked via signed-in Microsoft / SSO identity
        builtin_ids = tuple(item["tool_id"] for item in TOOL_CATALOG)
        placeholders = ",".join("?" for _ in builtin_ids)
        conn.execute(
            f"update tool_connections set connected = 1, account_email = ?, entra_role = ?, connected_at = coalesce(connected_at, ?) where user_id = ? and tool_id in ({placeholders})",
            (email, entra_role, ts, user_id, *builtin_ids),
        )
        conn.commit()


def list_tools(user_id: str) -> list[dict[str, Any]]:
    actor = user(user_id)
    ensure_default_connections(user_id)
    readiness = get_config().connector_readiness()
    with get_db() as conn:
        rows = conn.execute("select * from tool_connections where user_id = ?", (user_id,)).fetchall()
    by_id = {r["tool_id"]: dict(r) for r in rows}

    # Microsoft 365 and Teams are connected only through the live delegated session of this request.
    ms_session: dict[str, Any] | None = None
    try:
        from backend.connectors import ms_oauth

        ms_session = ms_oauth.current_session(user_id)
    except Exception:
        ms_session = None

    out: list[dict[str, Any]] = []
    for item in _all_tool_definitions(user_id):
        tid = item["tool_id"]
        saved = by_id.get(tid)
        connected = bool(saved["connected"]) if saved else False
        if tid in ("m365", "teams"):
            connected = ms_session is not None
            if ms_session:
                item = {**item, "scopes": sorted(x for x in ms_session.get("scopes", []) if "." in x and not x.startswith("."))}
        if tid == "github":
            # GitHub is account-token based, not SSO: it is connected only when the token + repo are configured.
            connected = connected and bool(readiness.get("github"))
        if tid == "gitlab":
            from backend.connectors import gitlab_client

            connected = gitlab_client.configured()          # token-based: connected exactly when GitLab is configured
        out.append({
            **item,
            "connected": connected,
            "live_env_configured": bool(readiness.get(tid, False) or (not item.get("builtin", True) and item.get("endpoint_url"))),
            "account_email": (ms_session or {}).get("ms_email") or actor["user_id"],
            "entra_role": (saved["entra_role"] if saved else actor.get("entra_role", actor["role"])),
            "connected_at": saved["connected_at"] if saved else None,
            "summary": _live_summary(tid, actor, item if not item.get("builtin", True) else None),
        })
    return out


def get_tool_history(user_id: str, tool_id: str | None = None, limit: int = 40) -> list[dict[str, Any]]:
    """Return signed-in user's connected tool activity & AI trace history (scoped strictly to user/tool)."""
    actor = user(user_id)
    with get_db() as conn:
        audits = conn.execute(
            "select seq, created_at, actor_id, action, resource, decision, detail from audit_ledger where actor_id = ? order by seq desc limit 80",
            (user_id,),
        ).fetchall()
        traces = conn.execute(
            "select trace_id, prompt, retrieval_tier, bedrock_provider, result_ok, created_at from session_traces where actor_id = ? order by created_at desc limit 40",
            (user_id,),
        ).fetchall()

    def _classify_tool(action: str, resource: str, detail: str) -> str:
        blob = f"{action} {resource} {detail}".lower()
        if any(k in blob for k in ("teams", "card", "meeting", "channel", "calendar")):
            return "teams"
        if any(k in blob for k in ("waypoint", "cr-", "req-", "crn", "tree", "icd")):
            return "waypoint"
        if any(k in blob for k in ("github", "pull request", "pr#", "commit_status", "codeowners", "workflow_run")):
            return "github"
        if any(k in blob for k in ("sharepoint", "m365", "word", "kr-", "doc", "upload", "approval", "inspect")):
            return "m365"
        return "all"

    items: list[dict[str, Any]] = []
    for r in audits:
        inferred = _classify_tool(r["action"], r["resource"], r["detail"])
        if tool_id and tool_id != "all" and inferred not in (tool_id, "all"):
            continue
        items.append({
            "id": f"AUD-{r['seq']}",
            "tool_id": inferred,
            "kind": r["action"],
            "target": r["resource"],
            "detail": r["detail"],
            "status": r["decision"],
            "timestamp": r["created_at"],
            "actor_email": actor.get("email", user_id),
        })

    for t in traces:
        prompt_l = (t["prompt"] or "").lower()
        inferred = "all"
        if any(k in prompt_l for k in ("teams", "meeting", "call", "channel")):
            inferred = "teams"
        elif any(k in prompt_l for k in ("waypoint", "req-", "cr-", "mass", "thermal", "housing")):
            inferred = "waypoint"
        elif any(k in prompt_l for k in ("github", "pull request", "branch", "pipeline", "actions")):
            inferred = "github"
        elif any(k in prompt_l for k in ("sharepoint", "doc", "rev", "torque", "kr-")):
            inferred = "m365"
        if tool_id and tool_id != "all" and inferred not in (tool_id, "all"):
            continue
        items.append({
            "id": t["trace_id"],
            "tool_id": inferred,
            "kind": "assistant_query",
            "target": t["retrieval_tier"] or "recall",
            "detail": t["prompt"],
            "status": "Verified" if t["result_ok"] else "Flagged",
            "timestamp": t["created_at"],
            "actor_email": actor.get("email", user_id),
        })

    items.sort(key=lambda x: x["timestamp"] or "", reverse=True)
    return items[:limit]


def set_connection(user_id: str, tool_id: str, connected: bool) -> list[dict[str, Any]]:
    meta = next((t for t in _all_tool_definitions(user_id) if t["tool_id"] == tool_id), None)
    if not meta:
        raise ValueError(f"Unknown tool: {tool_id}")
    actor = user(user_id)
    # Never persist an account address: the signed-in Microsoft identity lives only in the sealed session.
    email = actor["user_id"]
    entra_role = actor.get("entra_role", actor["role"])
    ts = now() if connected else None

    with get_db() as conn:
        conn.execute(
            """insert or replace into tool_connections
               (user_id, tool_id, connected, account_email, entra_role, scopes_json, connected_at)
               values (?, ?, ?, ?, ?, ?, ?)""",
            (
                user_id,
                tool_id,
                1 if connected else 0,
                email,
                entra_role,
                json.dumps(meta["scopes"]),
                ts,
            ),
        )
        conn.commit()

    action = "tool_connect" if connected else "tool_disconnect"
    append_audit(
        user_id,
        actor.get("team_space", "default"),
        action,
        f"tool:{tool_id}",
        "ALLOW",
        f"{'Connected' if connected else 'Disconnected'} {meta['name']} using login {email}",
    )
    emit(
        "teams" if tool_id == "teams" else ("waypoint" if tool_id == "waypoint" else "index"),
        f"{actor['role']} ({email}) {'connected' if connected else 'disconnected'} {meta['name']}",
        team_space=actor.get("team_space", "default"),
    )
    return list_tools(user_id)


def add_custom_tool(
    user_id: str,
    name: str,
    subtitle: str = "Custom Integration",
    description: str = "",
    endpoint_url: str = "",
    auth_mode: str = "account_sso",
) -> list[dict[str, Any]]:
    """Register a future tool connector and automatically connect it with the user's account credentials."""
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Tool name is required")
    actor = user(user_id)
    slug = re.sub(r"[^a-z0-9]+", "_", clean_name.lower()).strip("_")[:18] or "tool"
    tool_id = f"ext_{slug}_{uuid.uuid4().hex[:4]}"
    desc = description.strip() or f"Connected {clean_name} workspace linked to your signed-in account."
    sub = subtitle.strip() or "Extensible Connector"
    scopes = ["account.sso", "connector.read", "connector.write"]
    ts = now()

    with get_db() as conn:
        conn.execute(
            """insert into custom_tools
               (tool_id, owner_id, name, subtitle, description, endpoint_url, auth_mode, scopes_json, created_at)
               values (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (tool_id, user_id, clean_name, sub, desc, endpoint_url.strip(), auth_mode, json.dumps(scopes), ts),
        )
        conn.commit()

    append_audit(user_id, actor.get("team_space", "default"), "tool_register", f"tool:{tool_id}", "ALLOW", f"Added future tool {clean_name}")
    return set_connection(user_id, tool_id, True)


def remove_custom_tool(user_id: str, tool_id: str) -> list[dict[str, Any]]:
    actor = user(user_id)
    with get_db() as conn:
        row = conn.execute("select owner_id, name from custom_tools where tool_id = ?", (tool_id,)).fetchone()
        if not row:
            raise ValueError(f"Built-in tools cannot be removed (use Disconnect instead): {tool_id}")
        if row["owner_id"] not in (user_id, "shared"):
            raise PermissionError("Cannot remove another user's custom tool")
        conn.execute("delete from custom_tools where tool_id = ?", (tool_id,))
        conn.execute("delete from tool_connections where tool_id = ?", (tool_id,))
        conn.commit()
    append_audit(user_id, actor.get("team_space", "default"), "tool_remove", f"tool:{tool_id}", "ALLOW", f"Removed custom tool {row['name']}")
    return list_tools(user_id)
