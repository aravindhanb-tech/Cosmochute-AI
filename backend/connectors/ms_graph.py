"""Microsoft Graph Connector: Teams Adaptive Cards, Scoped Team Spaces & SharePoint Sync."""
import uuid
from typing import Any

from backend.core.config import get_config
from backend.core.store import emit, load, now, save


def get_sharepoint_embed_preview(file_rel: str, doc_id: str, access_group: str, actor_groups: tuple[str, ...] | list[str]) -> dict[str, Any]:
    """Return Graph embed preview metadata (POST /drives/{drive-id}/items/{item-id}/preview) after RBAC check."""
    if access_group not in actor_groups:
        return {
            "allowed": False,
            "reason": f"Microsoft Graph / Policy Gate blocked preview of {doc_id} (requires '{access_group}').",
            "fallback_owner": "CEO / Leadership or Systems / AI Engineer",
        }
    cfg = get_config()
    is_pdf = file_rel.lower().endswith(".pdf")
    return {
        "allowed": True,
        "mode": "graph_iframe" if cfg.ms_graph_tenant_id else ("pdf_native" if is_pdf else "parsed_excerpt"),
        "doc_id": doc_id,
        "file_url": f"/file/{file_rel}",
        "graph_preview_endpoint": f"/drives/kestrel-kr1/items/{doc_id}/preview",
        "sharepoint_web_url": f"https://cosmochute.sharepoint.com/sites/KestrelKR1/{file_rel}",
    }


def send_teams_card(
    team_space: str,
    title: str,
    summary: str,
    action_ref: dict[str, Any] | None = None,
    target_role: str = "all",
    access_group: str = "general",
) -> dict[str, Any]:
    """Emit a Microsoft Teams Adaptive Card scoped strictly to a Team Space & access group."""
    cards = load("teams_cards", [])
    card = {
        "card_id": f"CARD-{uuid.uuid4().hex[:6].upper()}",
        "team_space": team_space,
        "target_role": target_role,
        "access_group": access_group,
        "title": title,
        "summary": summary,
        "action_ref": action_ref or {},
        "created_at": now(),
        "status": "Active",
    }
    cards.insert(0, card)
    save("teams_cards", cards[:40])
    emit("teams", f"[{team_space}] {title}: {summary}", team_space=team_space)
    return card


def _seed_teams_cards() -> list[dict[str, Any]]:
    return [
        {
            "card_id": "CARD-KR1-302",
            "team_space": "space_systems_ai",
            "target_role": "role_systems_ai",
            "access_group": "systems",
            "title": "CR-302 · Housing_v4.step Mass & Thermal Drift",
            "summary": "+45.0 g mass drift (1845.0 g vs 1825.0 g max) & -2.5 C thermal gap vs REQ-089. Pre-staged for two-step Inspect Diff -> Approve.",
            "action_ref": {"type": "waypoint_cr", "id": "CR-302"},
            "created_at": "2026-12-14 09:15:00",
            "status": "Action Required",
        },
        {
            "card_id": "CARD-KR1-ICD",
            "team_space": "space_cad_mech",
            "target_role": "role_3d_cad",
            "access_group": "general",
            "title": "KR-ICD-MECH-001 Rev C Released in SharePoint",
            "summary": "Wheel hub M4 stainless fastener F-24 (3.5 Nm) & F-25 (6.0 Nm) verified and published to SharePoint library.",
            "action_ref": {"type": "doc_approval", "id": "KR-ICD-MECH-001"},
            "created_at": "2026-12-14 08:40:00",
            "status": "Released",
        },
        {
            "card_id": "CARD-EXEC-FREEZE",
            "team_space": "space_executive",
            "target_role": "role_ceo",
            "access_group": "exec_strategy",
            "title": "Friday Design Freeze — Executive Readiness Card",
            "summary": "1 open thermal/mass CR (CR-302) gated by Systems & Leadership before baseline lock.",
            "action_ref": {"type": "exec_brief"},
            "created_at": "2026-12-14 09:00:00",
            "status": "Active",
        },
    ]


def _seed_teams_messages() -> list[dict[str, Any]]:
    return [
        {
            "msg_id": "MSG-901",
            "channel": "#kr1-mechanical",
            "team_space": "space_cad_mech",
            "access_group": "general",
            "sender_id": "role_3d_cad",
            "sender_name": "CAD & Mechanical Engineer (System 1)",
            "sender_email": "system1@cosmochute.com",
            "sender_handle": "@system1",
            "text": "Uploaded Housing_v4.step to SharePoint after adding the mounting rib. @ai please cross-check REQ-089 mass and thermal margin.",
            "reply_by_ai": "Cosmo Assistant checked REQ-089: +45.0 g over 1825.0 g cap and -2.5 C thermal margin gap. Pre-staged CR-302 in WayPoint.",
            "mentions": ["@ai"],
            "timestamp": "2026-12-14 09:14:22",
        },
        {
            "msg_id": "MSG-902",
            "channel": "#kr1-avionics-systems",
            "team_space": "space_systems_ai",
            "access_group": "systems",
            "sender_id": "role_systems_ai",
            "sender_name": "Systems / AI Engineer",
            "sender_email": "ai@cosmochute.com",
            "sender_handle": "@ai",
            "text": "@system2 Reviewing CR-302 against ICD-MECH-001 and Housing thermal pad thickness before Friday Design Freeze.",
            "reply_by_ai": "Linked WayPoint CR-302 <-> GitLab Issue ISS-101 <-> SharePoint KR-ICD-MECH-001 Rev C.",
            "mentions": ["@system2"],
            "timestamp": "2026-12-14 09:22:10",
        },
        {
            "msg_id": "MSG-903",
            "channel": "#kr1-avionics-systems",
            "team_space": "space_systems_ai",
            "access_group": "systems",
            "sender_id": "role_system2",
            "sender_name": "Avionics & Power Engineer (System 2)",
            "sender_email": "system2@cosmochute.com",
            "sender_handle": "@system2",
            "text": "Confirmed KR-PWR-042 lunar hibernation SoC stays at >= 20% with 12W heater draw. Shared KR-TN-PWR-003 Rev A.",
            "reply_by_ai": "",
            "mentions": ["@ai", "@cto"],
            "timestamp": "2026-12-14 08:55:04",
        },
        {
            "msg_id": "MSG-904",
            "channel": "#kr1-mechanical",
            "team_space": "space_cad_mech",
            "access_group": "general",
            "sender_id": "role_system3",
            "sender_name": "Integration & Test Engineer (System 3)",
            "sender_email": "system3@cosmochute.com",
            "sender_handle": "@system3",
            "text": "Completed dry torque verification on wheel hub bolts F-24 (3.5 Nm) and F-25 (6.0 Nm) in Bay 2.",
            "reply_by_ai": "",
            "mentions": ["@system1"],
            "timestamp": "2026-12-14 08:18:45",
        },
        {
            "msg_id": "MSG-905",
            "channel": "#orchid-payload",
            "team_space": "space_executive",
            "access_group": "restricted",
            "sender_id": "role_cto",
            "sender_name": "CTO / Chief Architect",
            "sender_email": "cto@cosmochute.com",
            "sender_handle": "@cto",
            "text": "ORCHID payload mass stays strictly capped at 3.2 kg flight mass and 18 W peak power per KR-PLD-001 / KR-PLD-SPEC-007 Rev A.",
            "reply_by_ai": "ACL enforced: Restricted payload docs isolated from non-cleared spaces.",
            "mentions": ["@ceo", "@ai"],
            "timestamp": "2026-12-14 08:05:12",
        },
        {
            "msg_id": "MSG-906",
            "channel": "#leadership-ops",
            "team_space": "space_executive",
            "access_group": "vendor_pricing",
            "sender_id": "role_coo",
            "sender_name": "COO / Operations",
            "sender_email": "coo@cosmochute.com",
            "sender_handle": "@coo",
            "text": "@ceo CNC supplier lead-time quote uploaded for Kestrel housing batch before 4:15 PM budget check.",
            "reply_by_ai": "",
            "mentions": ["@ceo"],
            "timestamp": "2026-12-14 07:45:00",
        },
    ]


def list_teams_cards(groups: tuple[str, ...] | list[str], team_space: str | None = None) -> list[dict[str, Any]]:
    """Return Teams cards permitted for the signed-in user's Entra groups & Team Space."""
    cards = load("teams_cards", [])
    if not cards:
        cards = _seed_teams_cards()
        save("teams_cards", cards)
    out = []
    for c in cards:
        if c.get("access_group", "general") not in groups:
            continue
        if team_space == "space_intern_scoped" and c["team_space"] not in ("space_intern_scoped", "all"):
            continue
        out.append(c)
    return out


def list_teams_messages(groups: tuple[str, ...] | list[str], team_space: str | None = None) -> list[dict[str, Any]]:
    """Return live Teams channel conversations permitted for the user's Entra groups."""
    msgs = load("teams_messages", [])
    if not msgs:
        msgs = _seed_teams_messages()
        save("teams_messages", msgs)
    out = []
    for m in msgs:
        if m.get("access_group", "general") not in groups:
            continue
        if team_space == "space_intern_scoped" and m.get("access_group") != "general":
            continue
        out.append(m)
    return out


def publish_exec_brief(title: str, summary: str, blockers: list[str]) -> dict[str, Any]:
    """Deliver a concise CEO / Leadership executive brief without low-level CAD or code noise."""
    body = summary + (" | Blockers: " + "; ".join(blockers) if blockers else "")
    return send_teams_card(
        team_space="space_executive",
        title=title,
        summary=body,
        action_ref={"type": "exec_brief"},
        target_role="role_ceo",
        access_group="exec_strategy",
    )


def post_teams_message(user_id: str, summary: str, title: str | None = None, channel: str | None = None) -> dict[str, Any]:
    """Allow a signed-in user to post a manual message into their scoped Microsoft Teams channel."""
    import re
    from backend.core.auth import handle_for
    from backend.core.store import append_audit, user
    actor = user(user_id)
    text = summary.strip()
    if not text:
        raise ValueError("Message cannot be empty")
    h = handle_for(actor.get("email", ""), user_id)
    mentions = list(dict.fromkeys(re.findall(r"@[a-z0-9_]+", text.lower())))
    ch_name = (channel or "").strip() or (
        "#kr1-avionics-systems" if "systems" in actor.get("groups", []) else "#kr1-mechanical"
    )
    msg_entry = {
        "msg_id": f"MSG-{uuid.uuid4().hex[:6].upper()}",
        "channel": ch_name,
        "team_space": actor.get("team_space", "general"),
        "access_group": "general",
        "sender_id": user_id,
        "sender_name": actor.get("name", actor["role"]),
        "sender_email": actor.get("email", user_id),
        "sender_handle": h,
        "text": text,
        "reply_by_ai": "",
        "mentions": mentions,
        "timestamp": now(),
    }
    msgs = load("teams_messages", []) or _seed_teams_messages()
    msgs.insert(0, msg_entry)
    save("teams_messages", msgs[:80])
    append_audit(user_id, actor.get("team_space", "general"), "teams_message_post", f"teams:{ch_name}", "ALLOW", f"{h} posted in {ch_name}: {text[:80]}")
    return send_teams_card(
        team_space=actor.get("team_space", "general"),
        title=title or f"{h} · {ch_name}",
        summary=text,
        action_ref={"type": "manual_post", "by": user_id, "handle": h, "mentions": mentions, "channel": ch_name},
        target_role=user_id,
        access_group="general",
    )
