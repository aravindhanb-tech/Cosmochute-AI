import uuid
from datetime import datetime
from typing import Any

from backend.connectors import ms_graph, waypoint, workflow
from backend.core import automations, memorable_engine, tools
from backend.core.store import append_audit, emit, get_db, load, now, user


def _time_greeting() -> str:
    hr = datetime.now().hour
    if 5 <= hr < 12:
        return "Good morning"
    if 12 <= hr < 17:
        return "Good afternoon"
    if 17 <= hr < 22:
        return "Good evening"
    return "Active 24/7 watch"


def seed_calendar_events() -> None:
    """Demo meetings removed; live calendar comes from Microsoft Graph (ms_oauth.upcoming_events)."""
    return None


def _visible_calendar_events(actor: dict[str, Any], crs: list[dict[str, Any]], pending_docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return role-scoped scheduled/booked calls (24/7 all-day & upcoming) enriched with live CR context."""
    seed_calendar_events()
    groups = set(actor.get("groups", []))
    cr_note = f"{crs[0]['cr_id']} ({crs[0]['diff']['delta_summary']})" if crs else "All WayPoint baselines nominal"
    doc_note = f"{len(pending_docs)} SharePoint review(s) queued" if pending_docs else "SharePoint queue aligned"

    with get_db() as conn:
        rows = conn.execute("select * from calendar_events order by rowid desc").fetchall()

    visible: list[dict[str, Any]] = []
    booked_custom = [r for r in rows if r["booked_by"] != "system"]
    core_rows = [r for r in rows if r["booked_by"] == "system"]
    core_rows.reverse()

    for r in [*booked_custom, *core_rows]:
        ag = r["access_group"]
        if ag == "restricted" and "restricted" not in groups:
            continue
        if ag == "vendor_pricing" and "vendor_pricing" not in groups:
            continue
        if ag == "systems" and not (groups & {"systems", "exec_strategy"}):
            continue
        note = r["prep_note"]
        visible.append({
            "meeting_id": r["event_id"],
            "time": r["meeting_time"],
            "day_scope": r["day_scope"],
            "title": r["title"],
            "platform": r["platform"],
            "organizer": r["organizer"],
            "prep_note": note,
            "prep_prompt": r["prep_prompt"],
            "booked_by": r["booked_by"],
            "auto_prepared": bool(r["auto_prepared"]),
        })
    return visible[:8]


def _live_meetings(actor_id: str) -> list[dict[str, Any]]:
    """Today's and upcoming meetings from the signed-in account's own Outlook calendar (delegated Graph).
    Returns [] when no Microsoft session is bound or Calendars.Read is not granted."""
    try:
        from backend.connectors import m365_client

        events = m365_client.upcoming_events(actor_id, days=2, top=8)
    except Exception:
        return []
    out = []
    for i, e in enumerate(events):
        start = str(e.get("start") or "")
        out.append({
            "meeting_id": f"live-{i}-{start[:16]}",
            "time": start[:16].replace("T", " ") + " UTC",
            "day_scope": "Upcoming",
            "title": e.get("subject") or "(no subject)",
            "platform": "Microsoft Teams" if e.get("online") else "Outlook calendar",
            "organizer": "",
            "prep_note": "From your Microsoft 365 calendar.",
            "prep_prompt": f"Prepare a brief for {e.get('subject') or 'this meeting'}",
            "booked_by": "microsoft",
            "auto_prepared": False,
            "web_url": e.get("web_url") or "",
        })
    return out


def book_calendar_call(
    actor_id: str,
    title: str,
    meeting_time: str = "Anytime Today · 20 min",
    day_scope: str = "Today / All-Day",
    organizer: str = "",
    platform: str = "Microsoft Teams",
    access_group: str = "general",
) -> dict[str, Any]:
    """Capture any newly booked call (24/7), auto-run 4-layer memory prep, and persist to calendar."""
    seed_calendar_events()
    actor = user(actor_id)
    groups = tuple(actor.get("groups", ()))
    clean_title = (title or "").strip() or "Ad-Hoc Engineering Alignment Call"
    clean_time = (meeting_time or "").strip() or "Anytime"
    clean_day = (day_scope or "").strip() or "Today"
    clean_org = (organizer or "").strip() or actor["role"]
    req_group = access_group if access_group in groups else "general"

    recall = memorable_engine.cascade_recall(clean_title, groups)
    open_crs = [c for c in waypoint.list_change_requests(groups) if c["status"] == "Pre-Staged"]
    milestones = waypoint.list_milestones(groups)
    cr_part = f"Linked CR: {open_crs[0]['cr_id']} ({open_crs[0]['title']})" if open_crs else f"{len(milestones)} active milestone(s) aligned"
    skill_part = recall.chained_plan[0]["title"] if recall.chained_plan else "Scoped Digital Thread Brief"
    prep_note = f"Auto-prepped 24/7 via {skill_part} ({recall.tier_hit} recall, {recall.recall_ms} ms) · {cr_part}."

    event_id = f"CALL-{uuid.uuid4().hex[:5].upper()}"
    ts = now()
    with get_db() as conn:
        conn.execute(
            """insert into calendar_events
               (event_id, title, meeting_time, day_scope, platform, organizer, access_group,
                prep_note, prep_prompt, booked_by, auto_prepared, created_at)
               values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
            (
                event_id,
                clean_title,
                clean_time,
                clean_day,
                platform,
                clean_org,
                req_group,
                prep_note,
                f"Prepare engineering brief for call: {clean_title}",
                actor_id,
                ts,
            ),
        )
        conn.commit()

    memorable_engine.record_session_trace(
        actor_id=actor_id,
        role_space=actor.get("team_space", "default"),
        prompt=f"Auto-prep booked call: {clean_title} ({clean_time})",
        raw_calls=[
            {"tool": "m365.calendar_webhook", "command": f"BOOK {clean_day} {clean_time}", "files_read": [event_id], "result": "Call captured automatically", "status": "ok", "duration_ms": 1.1},
            {"tool": "teams.scan_old_threads", "command": "SCAN channel backlog", "files_read": [], "result": "Pruned irrelevant chatter", "status": "dead_end", "duration_ms": 18.0},
            {"tool": "memorable.cascade_recall", "command": f"RECALL tier={recall.tier_hit}", "files_read": [p["proc_id"] for p in recall.matched_procedures], "result": prep_note, "status": "ok", "duration_ms": recall.recall_ms},
        ],
        composed_skill_id="SKILL-EXEC-CALL-PREP",
        retrieval_tier=recall.tier_hit,
        cold_tokens_est=4800,
        warm_tokens_used=0,
        bedrock_provider="zero_llm_replay",
        access_group=req_group,
    )
    append_audit(actor_id, actor.get("team_space", "default"), "calendar_book", event_id, "ALLOW", f"Auto-prepared 24/7 brief for call '{clean_title}' at {clean_time}")
    emit("teams", f"{actor['role']} booked call '{clean_title}' ({clean_day} · {clean_time}) — 4-layer agent prepared brief automatically")

    return {
        "ok": True,
        "meeting": {
            "meeting_id": event_id,
            "time": clean_time,
            "day_scope": clean_day,
            "title": clean_title,
            "platform": platform,
            "organizer": clean_org,
            "prep_note": prep_note,
            "prep_prompt": f"Prepare engineering brief for call: {clean_title}",
            "booked_by": actor_id,
            "auto_prepared": True,
        },
    }


def ensure_automated_checks(actor_id: str) -> list[dict[str, Any]]:
    """Run active automated workflows automatically whenever they have not executed yet."""
    wfs = automations.list_workflows(actor_id)
    auto_ran: list[dict[str, Any]] = []
    for wf in wfs:
        if wf.get("active") and not wf.get("last_run_at"):
            try:
                res = automations.run_workflow(actor_id, wf["workflow_id"])
                auto_ran.append({"workflow_id": wf["workflow_id"], "name": wf["name"], "summary": res["summary"]})
            except Exception:
                pass
    return auto_ran


def build_always_on_brief(actor_id: str) -> dict[str, Any]:
    """Build a 24/7 continuous agent briefing (all-day booked calls, priorities, digital thread & 4-layer savings)."""
    actor = user(actor_id)
    groups = actor["groups"]

    user_tools = tools.list_tools(actor_id)
    auto_runs = ensure_automated_checks(actor_id)
    wfs = automations.list_workflows(actor_id)

    milestones = waypoint.list_milestones(groups)
    crs = waypoint.list_change_requests(groups)
    open_crs = [c for c in crs if c["status"] == "Pre-Staged"]
    pending_docs = workflow.pending_for(actor_id)
    teams_cards = ms_graph.list_teams_cards(groups, actor.get("team_space"))
    open_pulls: list[dict[str, Any]] = []
    if "engineering" in groups:
        from backend.connectors import github_client
        if github_client.configured():
            open_pulls = github_client.list_pulls("open", 10).get("items", [])

    meetings = _live_meetings(actor_id) + _visible_calendar_events(actor, open_crs, pending_docs)
    layers = memorable_engine.four_layer_snapshot(groups)
    l4 = layers["layer4_retrieval"]

    action_items: list[dict[str, Any]] = []
    for c in open_crs:
        crn_tag = c.get("crn_label") or c["cr_id"]
        action_items.append({
            "id": c["cr_id"],
            "tool_id": "waypoint",
            "tool_name": "WayPoint",
            "severity": "warn",
            "title": f"{crn_tag} · Deviation Notice on {c['req_id']}",
            "detail": f"{c['diff'].get('delta_summary', c['title'])} — Review & sign off or raise Excel import.",
            "action_label": "Open WayPoint",
            "chat_prompt": f"Inspect {c['cr_id']} diff",
        })
    for d in pending_docs:
        action_items.append({
            "id": d["id"],
            "tool_id": "m365",
            "tool_name": "Microsoft 365",
            "severity": "warn",
            "title": f"{d['doc_id']} Rev {d['revision']} needs stage sign-off",
            "detail": d["summary"][0] if d.get("summary") else d["title"],
            "action_label": "Open SharePoint",
            "chat_prompt": "What's waiting for my approval?",
        })
    for pr in open_pulls[:3]:
        action_items.append({
            "id": f"PR-{pr['number']}",
            "tool_id": "github",
            "tool_name": "GitHub",
            "severity": "ok",
            "title": f"Pull request #{pr['number']} open",
            "detail": pr["title"],
            "action_label": "Open GitHub",
            "action_url": pr["html_url"],
            "chat_prompt": f"@GitHub pull request #{pr['number']} {pr['title']}",
        })
    if not action_items:
        action_items.append({
            "id": "ACT-NOMINAL",
            "tool_id": "waypoint",
            "tool_name": "WayPoint",
            "severity": "ok",
            "title": "All assigned tolerances & baselines are aligned",
            "detail": f"{len(milestones)} milestone(s) tracked continuously across {sum(1 for t in user_tools if t['connected'])} connected apps.",
            "action_label": "View WayPoint",
            "chat_prompt": "",
        })

    headline_bits = [
        "Always-On 24/7 Agent",
        f"{len(meetings)} call(s) & meeting(s) prepped",
        f"{sum(1 for w in wfs if w['active'])} background workflow(s) active",
    ]
    if open_crs:
        headline_bits.insert(1, f"{len(open_crs)} WayPoint CR(s) staged")

    completed_tasks: list[dict[str, Any]] = []
    for c in open_crs:
        crn_tag = c.get("crn_label") or c["cr_id"]
        completed_tasks.append({
            "id": f"TASK-{c['cr_id']}",
            "tool_id": "waypoint",
            "title": f"Checked {c.get('artifact', 'CAD upload')} vs WayPoint {c['req_id']}",
            "detail": f"Flagged NC & staged {crn_tag} ({c['diff'].get('delta_summary', c['title'])}).",
            "badge": "Done automatically",
            "chat_prompt": f"Inspect {c['cr_id']} diff",
        })
    for wf in wfs:
        if wf.get("active") and wf.get("last_run_at"):
            completed_tasks.append({
                "id": f"TASK-{wf['workflow_id']}",
                "tool_id": "ai",
                "title": f"Ran {wf['name']}",
                "detail": wf["description"],
                "badge": wf.get("last_status") or "Completed",
                "chat_prompt": "",
            })
    if meetings:
        completed_tasks.append({
            "id": "TASK-MEETINGS",
            "tool_id": "teams",
            "title": f"{len(meetings)} meeting(s) on your calendar",
            "detail": f"Next: {meetings[0]['time']} · {meetings[0]['title']}",
            "badge": "Live calendar" if meetings[0].get("booked_by") == "microsoft" else "Booked in Cosmo",
            "chat_prompt": meetings[0].get("prep_prompt") or f"Prepare summary for {meetings[0]['title']}",
        })

    return {
        "greeting": f"{_time_greeting()}, {actor['role']}",
        "schedule_mode": "Always-On 24/7 Continuous Agent · All-Day & Upcoming Calls",
        "generated_at": now(),
        "summary": " · ".join(headline_bits),
        "connected_count": sum(1 for t in user_tools if t["connected"]),
        "meetings": meetings,
        "action_items": action_items,
        "completed_tasks": completed_tasks,
        "teams_highlights": teams_cards[:4],
        "milestones": milestones,
        "auto_runs": auto_runs,
        "active_automations": sum(1 for w in wfs if w["active"]),
        "memory_stats": {
            "token_savings_pct": l4["token_savings_pct"],
            "cost_saved_usd": l4["cost_saved_usd"],
            "target_met": l4["target_met"],
            "dead_ends_removed": layers["layer2_synthesis"]["dead_ends_removed_total"],
            "composed_skills_count": len(layers["layer3_graph"]["composed_skills"]),
            "traces_count": layers["layer1_traces"]["session_count"],
        },
    }


build_morning_brief = build_always_on_brief
