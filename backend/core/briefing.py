"""Always-On 24/7 Agent Briefing, Booked-Call Capture (All-Day / Any-Time) & 4-Layer Memory Prep."""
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
    """Seed default company meetings & engineering calls into persistent calendar_events if empty."""
    with get_db() as conn:
        cnt = conn.execute("select count(*) from calendar_events").fetchone()[0]
        if cnt > 0:
            return
        ts = now()
        seeds = [
            (
                "MTG-101",
                "Kestrel KR-1 Morning Mechanical & CAD Sync",
                "09:30 AM",
                "Today",
                "Microsoft Teams",
                "CAD & Mechanical Lead",
                "general",
                "Auto-checked Housing_v4.step tolerances & WayPoint REQ-089 baseline.",
                "Prepare summary for Kestrel KR-1 Morning Mechanical & CAD Sync",
                "system",
                1,
                ts,
            ),
            (
                "MTG-102",
                "Friday Design Freeze Readiness & CR Sign-Off",
                "11:00 AM",
                "Today",
                "Microsoft Teams",
                "Systems / AI Engineer",
                "systems",
                "CR-302 (+45.0 g, -2.5 C gap) & pending SharePoint revisions queued for two-step diff inspection.",
                "Summarize active milestones and design freeze blockers",
                "system",
                1,
                ts,
            ),
            (
                "MTG-103",
                "ORCHID Payload Thermal & Mass Envelope Review",
                "02:00 PM",
                "Today",
                "Microsoft Teams",
                "CEO / Leadership",
                "restricted",
                "Confirmed ORCHID payload 3.2 kg mass & 18 W peak power allocation limits.",
                "What is the ORCHID payload mass allocation?",
                "system",
                1,
                ts,
            ),
            (
                "MTG-104",
                "Supplier CNC Machining & Executive Budget Check",
                "04:15 PM",
                "Today",
                "Microsoft Teams",
                "COO / Operations",
                "vendor_pricing",
                "Vendor machining pricing dossier and design freeze cost impact pre-loaded.",
                "What is the vendor pricing for housing CNC machining?",
                "system",
                1,
                ts,
            ),
            (
                "MTG-105",
                "Sub-Assembly Fastener Torque & Lab QA Walkthrough",
                "03:00 PM",
                "Today",
                "Microsoft Teams",
                "Integration & Test Engineer",
                "general",
                "Verified released F-24 (3.5 Nm) and F-25 (6.0 Nm) fastener torque values.",
                "What torque for the wheel motor mount?",
                "system",
                1,
                ts,
            ),
        ]
        conn.executemany(
            """insert into calendar_events
               (event_id, title, meeting_time, day_scope, platform, organizer, access_group,
                prep_note, prep_prompt, booked_by, auto_prepared, created_at)
               values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            seeds,
        )
        conn.commit()


def _visible_calendar_events(actor: dict[str, Any], crs: list[dict[str, Any]], pending_docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return role-scoped scheduled/booked calls (24/7 all-day & upcoming) enriched with live CR context."""
    seed_calendar_events()
    groups = set(actor.get("groups", []))
    cr_note = f"{crs[0]['cr_id']} ({crs[0]['diff']['delta_summary']})" if crs else "All WayPoint baselines nominal"
    doc_note = f"{len(pending_docs)} SharePoint review(s) queued" if pending_docs else "SharePoint queue aligned"

    with get_db() as conn:
        rows = conn.execute("select * from calendar_events order by rowid desc").fetchall()

    visible: list[dict[str, Any]] = []
    # Keep deterministic ordering: newly booked user calls first, then core daily calls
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
        if r["event_id"] == "MTG-101":
            note = f"Auto-checked Housing_v4.step tolerances & WayPoint REQ-089 ({cr_note})."
        elif r["event_id"] == "MTG-102":
            note = f"{cr_note} · {doc_note}. Ready for two-step diff inspection."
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

    # Run 4-layer recall + live digital thread snapshot to auto-prepare the call brief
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
    open_mrs = [m for m in load("mrs", []) if m.get("status") == "Open"]

    meetings = _visible_calendar_events(actor, open_crs, pending_docs)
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
    if open_mrs and ("engineering" in groups or "systems" in groups):
        action_items.append({
            "id": open_mrs[0]["id"],
            "tool_id": "gitlab",
            "tool_name": "GitLab",
            "severity": "ok",
            "title": f"Merge Request {open_mrs[0]['id']} open",
            "detail": open_mrs[0]["title"],
            "action_label": "Open GitLab",
            "chat_prompt": "",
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
            "title": f"Prepared briefs for {len(meetings)} engineering call(s) today",
            "detail": f"Next: {meetings[0]['time']} · {meetings[0]['title']}",
            "badge": "Auto-prepped",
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
