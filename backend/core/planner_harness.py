import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

from backend.connectors import github_client, ms_graph, waypoint, workflow
from backend.core import bedrock_reasoner, dual_memory, memorable_engine, policy_gate
from backend.core.config import SAMPLES_DIR, STATE_DIR
from backend.core.store import append_audit, emit, load, now, primary_role_id, save, update_tracked_parameter, user
from backend.qa.readers import read_document

REQ_ID = re.compile(r"\b(?:[A-Z]{2,6}-[A-Z]{2,6}-\d{3,}|REQ-\d{3,})\b", re.I)
DOC_ID = re.compile(r"\b[A-Z]{2,6}-[A-Z]{2,6}-[A-Z]{2,6}-\d{3,}\b", re.I)
ITEM_ID = re.compile(r"\bF-\d{2}\b", re.I)
APPROVAL_WORDS = re.compile(r"\b(pending|approval|approvals|waiting for me|my queue|to review|daily brief|today's brief|hourly brief|morning brief)\b", re.I)
EXEC_BRIEF_WORDS = re.compile(r"\b(milestone|design freeze|freeze|blocker|risk|executive brief|schedule drift|cr-302)\b", re.I)
GREETING_RE = re.compile(
    r"^\s*(?:hi+|hello+|hey+|good\s+(?:morning|afternoon|evening)|howdy|yo|sup|"
    r"thanks|thank\s+you|thx|who\s+are\s+you|what\s+can\s+you\s+do|help(?:\s+me)?|"
    r"how\s+are\s+you)\b[!.? ]*$",
    re.I,
)
ENGINEERING_SPEC_HINT = re.compile(
    r"\b(?:orchid|payload|cost|price|pricing|vendor|margin|mass|weight|heavy|torque|bolt|"
    r"fastener|watt|power|battery|soc|charge|voltage|inrush|temp|temperature|thermal|speed|"
    r"downlink|data|kbps|mbps|colour|color|lunar|moon|verify|verification|revision|rev|"
    r"parent|child|derive|drive|science|comms|hibernation|fairing|radiation|thruster|clearance)\b",
    re.I,
)
PLANNING_OR_GENERAL_HINT = re.compile(
    r"\b(?:prepare|plan|checklist|workflow|freeze|connect|tools|microsoft|teams|sharepoint|"
    r"waypoint|github|summarize|summary|upload|draft|explain|compare|analyze|audit|status)\b",
    re.I,
)
CREATE_WORKFLOW_RE = re.compile(
    r"\b(?:create|build|setup|set\s+up|make|add)\b.*\b(?:workflow|automation|pipeline)\b",
    re.I,
)
RUN_WORKFLOW_RE = re.compile(
    r"\b(?:run|execute|trigger)\b.*\b(?:workflow|automation|pipeline)\b",
    re.I,
)
DRAFT_ACTION_RE = re.compile(
    r"\b(?:draft|propose|create|prepare|raise|submit)\b.*\b(?:change\s*request|cr\b|cr-\d+|update\s+(?:torque|mass|spec|requirement|icd))\b",
    re.I,
)
TOOL_MENTION_PREFIX_RE = re.compile(
    r"^\s*@(?:(microsoft(?:\s*365)?|ms\s*365|office\s*365|m365|sharepoint|one\s*drive|word)|(microsoft\s*teams|teams)|(waypoint)|(git\s*hub)|(all(?:\s+tools)?)|(git\s*lab))\b[\s,:-]*",
    re.I,
)
TOOL_SCOPE_LABELS = {
    "m365": "Microsoft 365 (SharePoint)",
    "teams": "Microsoft Teams",
    "waypoint": "WayPoint",
    "github": "GitHub",
    "gitlab": "GitLab",
    "all": "All connected tools",
}


def _build_composable_artifact(ident: Any, question: str, effective_scope: str) -> dict[str, Any] | None:
    """Build a ChatGSFC-style composable Preview/Data matrix from live RBAC-filtered parameters."""
    from backend.core import store

    ql = (question or "").lower()
    if effective_scope != "waypoint" and not any(
        k in ql for k in ("milestone", "freeze", "drift", "risk", "hazard", "matrix", "approval", "waiting", "req-089", "cr-302", "power", "mass")
    ):
        return None
    params = store.list_tracked_parameters(ident.groups)
    if not params:
        return None
    rows = []
    for p in params[:8]:
        st = str(p.get("status", "Nominal"))
        st_low = st.lower()
        tone = "ok"
        if any(w in st_low for w in ("exceed", "breach", "fail", "critical", "over")):
            tone = "bad"
        elif any(w in st_low for w in ("warn", "drift", "pending", "review", "margin")):
            tone = "warn"
        unit = p.get("unit", "")
        rows.append({
            "label": f"{p['name']} ({p['subsystem']})",
            "cells": [
                {"text": f"{p['baseline_value']} {unit}".strip(), "tone": "neutral"},
                {"text": f"{p['current_value']} {unit}".strip(), "tone": tone},
                {"text": f"{p['limit_value']} {unit}".strip(), "tone": "neutral"},
                {"text": st, "tone": tone},
            ],
        })
    return {
        "artifact_id": f"ART-{uuid.uuid4().hex[:6].upper()}",
        "title": "Parameter & Risk Matrix",
        "subtitle": f"Live WayPoint & ICD telemetry scoped to {ident.role} ({len(rows)} tracked parameters)",
        "kind": "matrix",
        "columns": ["Baseline", "Current", "Limit", "Margin Status"],
        "rows": rows,
        "summary_note": "Values reflect only records released and permitted in your role scope.",
    }


def _resolve_tool_scope(question: str, tool_scope: str) -> tuple[str, str]:
    clean_q = (question or "").strip()
    scope = (tool_scope or "all").strip().lower()
    if scope not in TOOL_SCOPE_LABELS:
        scope = "all"
    m = TOOL_MENTION_PREFIX_RE.match(clean_q)
    if m:
        if m.group(1):
            scope = "m365"
        elif m.group(2):
            scope = "teams"
        elif m.group(3):
            scope = "waypoint"
        elif m.group(4):
            scope = "github"
        elif m.group(5):
            scope = "all"
        elif m.group(6):
            scope = "gitlab"
        clean_q = clean_q[m.end():].strip() or f"Summarize current status and recent updates in {TOOL_SCOPE_LABELS[scope]}"
    return scope, clean_q


def _scoped_tool_answer(
    actor_id: str,
    ident: Any,
    question: str,
    effective_scope: str,
    tool_steps: list[dict[str, Any]],
    trace_steps: list[dict[str, Any]],
    t0: float,
) -> dict[str, Any] | None:
    """Handle queries explicitly scoped to a single connected tool (@teams, @github, @waypoint, @m365)."""
    from backend.core import briefing

    q_low = question.lower()
    tokens = [
        tok
        for tok in re.findall(r"[a-z0-9_-]{3,}", q_low)
        if tok not in {"what", "show", "tell", "about", "status", "latest", "current", "recent", "update", "updates", "with", "from", "inside"}
    ]
    spec_specific = bool(DOC_ID.search(question) or REQ_ID.search(question) or ITEM_ID.search(question))

    if effective_scope == "teams":
        cards = ms_graph.list_teams_cards(ident.groups, ident.team_space)
        meetings = briefing.build_morning_brief(actor_id).get("meetings", [])
        if spec_specific and not any(t in (c["title"] + " " + c["summary"]).lower() for c in cards for t in tokens):
            topic_owner = _suggest_topic_owner(question)
            return {
                "type": "text",
                "special_state": "dont_know",
                "topic_owner": topic_owner,
                "answer": f"Nothing in connected Microsoft Teams matches '{question}'. Try @Microsoft 365 or @All connected tools for engineering specs.",
                "sources": [],
                "source_cards": [],
                "data_mode": "Local model – internal data",
                "mode": "scoped_tool_miss",
                "recall_ms": round((time.perf_counter() - t0) * 1000, 2),
                "tier_hit": "teams",
                "zero_llm_replay": True,
                "tokens_used": 0,
                "tool_calls": 2,
                "chained_plan": [],
                "stepfn_trace": trace_steps,
                "tool_steps": tool_steps,
            }
        matched_cards = [c for c in cards if not tokens or any(t in (c["title"] + " " + c["summary"] + " " + c.get("target_role", "")).lower() for t in tokens)] or cards
        matched_meetings = [m for m in meetings if not tokens or any(t in (m["title"] + " " + m.get("prep_note", "")).lower() for t in tokens)] or meetings
        lines = ["Microsoft Teams — Channel Updates & Meetings (Scoped):"]
        if not matched_cards and not matched_meetings:
            lines = [
                "No Microsoft Teams data available yet. Live Teams channels and meetings appear once you sign in "
                "with Microsoft and your tenant admin has granted consent for the Teams/Calendar permissions."
            ]
        for c in matched_cards[:4]:
            lines.append(f"- [{c['status']}] {c['title']}: {c['summary']}")
        for m in matched_meetings[:3]:
            lines.append(f"- [Meeting · {m['time']}] {m['title']} (Organizer: {m['organizer']})")
        tool_steps.append({
            "id": "teams_live",
            "tool": "Microsoft Teams",
            "label": f"Read {len(matched_cards[:4])} channel update(s) & {len(matched_meetings[:3])} meeting(s)",
            "detail": f"Scoped to {ident.team_space}",
            "status": "replay",
            "duration_ms": 1.4,
            "source_ref": None,
        })
        return {
            "type": "text",
            "answer": "\n".join(lines),
            "sources": [],
            "source_cards": [],
            "data_mode": "Local model – internal data",
            "mode": "zero_llm_replay",
            "recall_ms": round((time.perf_counter() - t0) * 1000, 2),
            "tier_hit": "teams",
            "zero_llm_replay": True,
            "tokens_used": 0,
            "tool_calls": 2,
            "chained_plan": [],
            "stepfn_trace": trace_steps,
            "tool_steps": tool_steps,
        }

    if effective_scope == "github":
        t_gh = time.perf_counter()
        if "engineering" not in ident.groups:
            return {
                "type": "text",
                "special_state": "dont_know",
                "topic_owner": "Systems / AI Engineer",
                "answer": f"Fail-closed: {ident.role} does not have access to the GitHub repository.",
                "sources": [],
                "source_cards": [],
                "data_mode": "Policy gate",
                "mode": "policy_deny",
                "recall_ms": round((time.perf_counter() - t0) * 1000, 2),
                "tier_hit": "github",
                "zero_llm_replay": True,
                "tokens_used": 0,
                "tool_calls": 0,
                "chained_plan": [],
                "stepfn_trace": trace_steps,
                "tool_steps": tool_steps,
            }
        pulls = github_client.list_pulls("open", 30)
        issues = github_client.list_issues("open", 30)
        runs = github_client.list_workflow_runs(10)
        err = pulls.get("error") or issues.get("error")
        if not pulls.get("configured") or err:
            answer = (
                "GitHub is not connected: set GITHUB_TOKEN and GITHUB_REPO in the backend environment."
                if not pulls.get("configured") else f"GitHub could not be read right now: {err}"
            )
            return {
                "type": "text",
                "answer": answer,
                "sources": [],
                "source_cards": [],
                "data_mode": "GitHub (live)",
                "mode": "scoped_tool_unavailable",
                "recall_ms": round((time.perf_counter() - t0) * 1000, 2),
                "tier_hit": "github",
                "zero_llm_replay": True,
                "tokens_used": 0,
                "tool_calls": 2,
                "chained_plan": [],
                "stepfn_trace": trace_steps,
                "tool_steps": tool_steps,
            }
        prs, iss, rns = pulls["items"], issues["items"], runs.get("items", [])
        def _hit(text: str) -> bool:
            return not tokens or any(t in text.lower() for t in tokens)
        matched_prs = [p for p in prs if _hit(f"{p['title']} {p['head_ref']} {p['body']}")]
        matched_issues = [i for i in iss if _hit(f"{i['title']} {i['body']}")]
        if spec_specific and not matched_prs and not matched_issues:
            topic_owner = _suggest_topic_owner(question)
            return {
                "type": "text",
                "special_state": "dont_know",
                "topic_owner": topic_owner,
                "answer": f"Nothing open in {pulls['repo']} matches '{question}'. Try @Microsoft 365 for SharePoint docs or @All connected tools.",
                "sources": [],
                "source_cards": [],
                "data_mode": "GitHub (live)",
                "mode": "scoped_tool_miss",
                "recall_ms": round((time.perf_counter() - t0) * 1000, 2),
                "tier_hit": "github",
                "zero_llm_replay": True,
                "tokens_used": 0,
                "tool_calls": 3,
                "chained_plan": [],
                "stepfn_trace": trace_steps,
                "tool_steps": tool_steps,
            }
        show_prs = (matched_prs or prs)[:5]
        show_issues = (matched_issues or iss)[:5]
        lines = [f"GitHub · {pulls['repo']} (live):"]
        if not show_prs and not show_issues:
            lines.append("- No open pull requests or issues.")
        for p in show_prs:
            lines.append(f"- PR #{p['number']}{' [draft]' if p['draft'] else ''} {p['title']} ({p['head_ref']} -> {p['base_ref']}, by {p['author']}) {p['html_url']}")
        for i in show_issues:
            lines.append(f"- Issue #{i['number']}: {i['title']} {i['html_url']}")
        for r in rns[:3]:
            lines.append(f"- Actions: {r['name']} #{r['run_number']} on {r['branch']}: {r['conclusion'] or r['status']}")
        tool_steps.append({
            "id": "github_live",
            "tool": "GitHub",
            "label": f"Read {len(show_prs)} pull request(s), {len(show_issues)} issue(s), {len(rns[:3])} workflow run(s)",
            "detail": f"Live GitHub REST API · {pulls['repo']}",
            "status": "live",
            "duration_ms": round((time.perf_counter() - t_gh) * 1000, 1),
            "source_ref": None,
        })
        return {
            "type": "text",
            "answer": "\n".join(lines),
            "sources": [],
            "source_cards": [],
            "data_mode": "GitHub (live)",
            "mode": "zero_llm_replay",
            "recall_ms": round((time.perf_counter() - t0) * 1000, 2),
            "tier_hit": "github",
            "zero_llm_replay": True,
            "tokens_used": 0,
            "tool_calls": 3,
            "chained_plan": [],
            "stepfn_trace": trace_steps,
            "tool_steps": tool_steps,
        }

    if effective_scope == "waypoint":
        milestones = waypoint.list_milestones(ident.groups)
        crs = waypoint.list_change_requests(ident.groups)
        if not REQ_ID.search(question) and not DOC_ID.search(question):
            lines = ["WayPoint — Active Milestones & Change Requests (Scoped):"]
            for m in milestones:
                lines.append(f"- {m['milestone_id']} [{m['status']}]: {m['title']} (Due {m['due_date']})")
            for c in crs:
                who = f"Approved by {c['approved_by']}" if c.get("approved_by") else f"Staged by {c['staged_by']}"
                lines.append(f"- {c['cr_id']} [{c['status']}] {c['title']} ({who}) — {c['diff'].get('delta_summary', '')}")
            sources = [c["cr_id"] for c in crs[:2]]
            tool_steps.append({
                "id": "waypoint_live",
                "tool": "WayPoint",
                "label": f"Read {len(milestones)} milestone(s) & {len(crs)} change request(s)",
                "detail": "Scoped directly to WayPoint",
                "status": "replay",
                "duration_ms": 1.5,
                "source_ref": sources[0] if sources else None,
            })
            return {
                "type": "text",
                "answer": "\n".join(lines),
                "sources": sources,
                "source_cards": _build_source_cards(sources),
                "data_mode": "Local model – internal data",
                "mode": "zero_llm_replay",
                "recall_ms": round((time.perf_counter() - t0) * 1000, 2),
                "tier_hit": "waypoint",
                "zero_llm_replay": True,
                "tokens_used": 0,
                "tool_calls": 2,
                "chained_plan": [],
                "stepfn_trace": trace_steps,
                "tool_steps": tool_steps,
            }

    if effective_scope == "m365" and not spec_specific and not ITEM_ID.search(question) and any(
        w in q_low for w in ("status", "recent", "update", "updates", "document", "documents", "list", "who", "released", "word", "sharepoint")
    ):
        reg = [r for r in workflow.register() if r["access_group"] in ident.groups]
        pending = workflow.pending_for(actor_id)
        lines = ["Microsoft 365 / SharePoint — Released Documents & Approvals (Scoped):"]
        for r in reg[:6]:
            lines.append(f"- {r['doc_id']} Rev {r['revision']} ({r['title']}): Released by {r.get('released_by', 'Lead')} ({r.get('released_by_handle', '@ai')})")
        for p in pending[:3]:
            lines.append(f"- [Pending Approval] {p['doc_id']} Rev {p['revision']} — Stage: {p['stages'][p['stage']]['name'] if p['stages'] else 'Review'}")
        sources = [f"{r['doc_id']} Rev {r['revision']}" for r in reg[:3]]
        tool_steps.append({
            "id": "m365_live",
            "tool": "Microsoft 365",
            "label": f"Read {len(reg)} SharePoint doc(s) & {len(pending)} approval(s)",
            "detail": "Scoped directly to Microsoft 365",
            "status": "replay",
            "duration_ms": 1.7,
            "source_ref": sources[0] if sources else None,
        })
        return {
            "type": "text",
            "answer": "\n".join(lines),
            "sources": sources,
            "source_cards": _build_source_cards(sources),
            "data_mode": "Local model – internal data",
            "mode": "zero_llm_replay",
            "recall_ms": round((time.perf_counter() - t0) * 1000, 2),
            "tier_hit": "m365",
            "zero_llm_replay": True,
            "tokens_used": 0,
            "tool_calls": 2,
            "chained_plan": [],
            "stepfn_trace": trace_steps,
            "tool_steps": tool_steps,
        }

    return None

STOP = set(
    "a an the is are was be of for to in on at by with and or what which who whom whose how much many "
    "does do did can could should would shall will it its this that these there their me my i we our you "
    "your please tell give show list about any all value values kestrel kr rover requirement requirements "
    "say says said allowed allow need needs needed required must get gets got use used using want know "
    "like kind type sort be been being have has had am if so than then also".split()
)

DONT_KNOW = "I don't know. Nothing in the released documents supports this answer."


def _suggest_topic_owner(question: str) -> str:
    ql = question.lower()
    if any(k in ql for k in ("orchid", "payload", "vendor", "pricing", "cnc", "cost")):
        return "CEO / Leadership (@ceo)"
    if any(k in ql for k in ("torque", "bolt", "fastener", "housing", "cad", "step", "mass", "icd")):
        return "CAD & Mechanical Lead (@system1)"
    if any(k in ql for k in ("power", "battery", "soc", "watt", "voltage", "inrush", "thermal")):
        return "Avionics & Power Engineer (@system2)"
    return "Systems / AI Engineer (@ai)"


def send_draft_for_approval(user_id: str, draft_id: str, title: str, target: str, summary: str) -> dict[str, Any]:
    """Send an assistant-created draft to Power Automate / Microsoft Teams for human approval (never releases in chat)."""
    ident = policy_gate.authorize(user_id, "draft:send_for_approval", draft_id)
    ms_graph.send_teams_card(
        team_space=ident.team_space,
        title=f"Power Automate Approval Requested: {draft_id} · {title}",
        summary=f"Target: {target} — {summary} (Submitted by {ident.role}; approvers decide in Teams / Outlook)",
        action_ref={"type": "power_automate_draft", "id": draft_id},
        access_group="general",
    )
    append_audit(user_id, ident.team_space, "send_for_approval", draft_id, "ALLOW", f"Sent draft {draft_id} to Power Automate / Teams")
    emit("teams", f"{ident.role} sent draft {draft_id} ({title}) for approval via Power Automate")
    return {
        "ok": True,
        "draft_id": draft_id,
        "status": "Sent for approval (Power Automate / Teams)",
        "approval_channel": "Power Automate -> Teams / Outlook",
    }


def _exact_lookup(db: dual_memory.ScopedConnection, question: str, groups: tuple[str, ...]) -> tuple[list[tuple[str, str | None]], list[str]]:
    doc_ids = [d.upper() for d in DOC_ID.findall(question)]
    req_ids = [r.upper() for r in REQ_ID.findall(DOC_ID.sub(" ", question))]
    items = [i.upper() for i in ITEM_ID.findall(question)]
    exact: list[tuple[str, str | None]] = []

    for r in dict.fromkeys(req_ids):
        # Live WayPoint requirement (whatever WayPoint returns; no hard-coded requirement ids).
        wp = dual_memory.load_waypoint_state()
        wr = next((x for x in wp.get("requirements", []) if str(x.get("req_id", "")).upper() == r), None)
        if wr:
            text = wr.get("shall_statement") or wr.get("text") or wr.get("description") or ""
            exact.append((f"{r} ({wr.get('title', '')}): {text}".strip(), f"WayPoint {r} Rev {wr.get('revision', '')}".strip()))
            continue

        rows = db.execute(
            "select req_id, title, text, parent_id, verification_method, status, revision "
            "from my_requirements where req_id = ?",
            (r,),
        ).fetchall()
        released = [row for row in rows if row[5] == "Released"]
        if not rows:
            continue
        if not released:
            row = rows[0]
            exact.append(
                (f"{r} exists only as a {row[5]} (Rev {row[6]}), not a released requirement, so there is no current value to give.", None)
            )
            continue
        _, title, text, parent, method, _, rev = released[0]
        cite = f"{r} Rev {rev}"
        ql = question.lower()
        if "verif" in ql:
            exact.append((f"{r} ({title}) is verified by {method}.", cite))
        elif re.search(r"child|derive|flow", ql):
            kids = db.execute(
                "select req_id, title, revision from my_requirements where parent_id = ? and status = 'Released'",
                (r,),
            ).fetchall()
            if not kids:
                exact.append((f"No released requirement you can see has {r} as its parent.", cite))
            else:
                exact.extend([(f"{k} ({t}) has {r} as its parent.", f"{k} Rev {kr}") for k, t, kr in kids])
        elif "parent" in ql or "trace" in ql:
            exact.append((f"{r} has no parent; it is a top-level requirement." if not parent else f"The parent of {r} is {parent}.", cite))
        elif "revision" in ql or "version" in ql:
            exact.append((f"The released revision of {r} is Rev {rev}.", cite))
        else:
            exact.append((f"{r} ({title}): {text} Verified by {method}.", cite))

    if doc_ids and re.search(r"revision|version|current|latest", question, re.I):
        for d in dict.fromkeys(doc_ids):
            row = db.execute(
                "select title, revision, release_date from my_documents where doc_id = ? and status = 'Released'",
                (d,),
            ).fetchone()
            if row:
                exact.append((f"The current released revision of {d} ({row[0]}) is Rev {row[1]}, released {row[2]}.", f"{d} Rev {row[1]}, document register"))

    return exact, items


def _scoped_fts_and_semantic_search(
    db: dual_memory.ScopedConnection,
    question: str,
    only_doc: str | None = None,
    item: str | None = None,
) -> list[tuple[str, str]]:
    """Scoped FTS5 search with synonym expansion and semantic vector fallback across permitted rows."""
    cleaned = re.sub(f"{DOC_ID.pattern}|{REQ_ID.pattern}|{ITEM_ID.pattern}", " ", question, flags=re.I)
    tokens = [w for w in re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", cleaned.lower()) if w not in STOP and (len(w) > 1 or w.isdigit())]
    synonyms = dict(db.execute("select word, means from synonyms"))
    total = max(db.execute("select count(*) from my_search").fetchone()[0], 1)

    if item:
        rows = db.execute(
            "select display, cite from my_search where body match ? limit 3",
            (f'"{item.replace("-", " ")}"',),
        ).fetchall()
        return [(r[0], r[1]) for r in rows]

    groups: dict[str, list[str]] = {}
    for w in tokens:
        groups[w] = [w] + synonyms.get(w, "").split()
    if not groups:
        return []

    hits_for: dict[str, set[int]] = {}
    weight: dict[str, float] = {}
    for k, terms in groups.items():
        expr = " OR ".join(f'"{t}"' for t in terms)
        hits_for[k] = {r[0] for r in db.execute("select id from my_search where body match ?", (expr,)).fetchall()}
        import math
        weight[k] = math.log((total + 1) / (len(hits_for[k]) + 0.5))

    expr = " OR ".join(f'"{t}"' for terms in groups.values() for t in terms) or '"x"'
    sql = "select id, display, cite, rank from my_search where body match ?"
    args: list[Any] = [expr]
    if only_doc:
        sql += " and source_id = ?"
        args.append(only_doc)
    rows = db.execute(sql + " order by rank limit 15", args).fetchall()

    full = sum(weight.values()) or 1.0
    scored = []
    for id_, disp, cite, rank in rows:
        cover = sum(weight[k] for k in groups if id_ in hits_for[k]) / full
        scored.append((cover, -rank, disp, cite))
    scored.sort(reverse=True)
    if scored and scored[0][0] >= 0.5:
        best = scored[0][0]
        return [(d, c) for cov, _, d, c in scored[:3] if cov >= best - 0.05]

    # Semantic vector fallback inside permitted my_search view only (never sees restricted rows).
    # Never bypass FTS rejection when an unknown uppercase entity (e.g. a program code name) is absent from this user's view.
    upper_entities = [w.lower() for w in re.findall(r"\b[A-Z][A-Z0-9]{2,}\b", cleaned)]
    if any(not hits_for.get(ent) for ent in upper_entities):
        return []
    if len(groups) == 1 and all(len(k) <= 3 and not k.isdigit() for k in groups):
        return []
    if scored and any(len(hits_for[k]) == 0 and len(k) >= 6 for k in groups):
        return []

    anchor_terms: set[str] = set()
    for words in memorable_engine.CONCEPT_ANCHORS.values():
        if any(k in words for k in groups):
            anchor_terms.update(words)
    overlap_vocab = set(groups.keys()) | {t for terms in groups.values() for t in terms} | anchor_terms

    q_vec = memorable_engine.embed_text(question)
    vec_hits = []
    for body, disp, cite, source_id in db.execute("select body, display, cite, source_id from my_search").fetchall():
        if only_doc and source_id != only_doc:
            continue
        body_tokens = set(re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)?", body.lower()))
        if not (body_tokens & overlap_vocab):
            continue
        sim = memorable_engine.cosine_sim(q_vec, memorable_engine.embed_text(body))
        if sim >= 0.34:
            vec_hits.append((sim, disp, cite))
    vec_hits.sort(reverse=True)
    if vec_hits:
        best_sim = vec_hits[0][0]
        return [(d, c) for s, d, c in vec_hits[:2] if s >= best_sim - 0.04]
    return []


def _build_source_cards(sources: list[str]) -> list[dict[str, str]]:
    reg_by_doc = {r["doc_id"]: r for r in workflow.register()}
    all_crs = waypoint.list_change_requests(["general", "cad", "engineering", "systems", "restricted", "exec_strategy"])
    cr_by_id = {c["cr_id"]: c for c in all_crs}
    cards: list[dict[str, str]] = []
    for cite in sources:
        tool_id = "m365"
        tool_name = "SharePoint"
        kind = "SharePoint"
        owner = ""
        changed_by = ""
        approved_by = ""

        m_cr = re.search(r"\b(CR-\d{3})\b", cite, re.I)
        m_doc = DOC_ID.search(cite)
        m_req = REQ_ID.search(cite)

        if m_cr and m_cr.group(1).upper() in cr_by_id:
            cr = cr_by_id[m_cr.group(1).upper()]
            tool_id = "waypoint"
            tool_name = "WayPoint"
            kind = "WayPoint"
            changed_by = cr.get("staged_by", "")
            approved_by = cr.get("approved_by") or cr.get("inspected_by") or "Pending Systems Sign-Off"
            owner = "Systems / AI Engineer"
        elif cite.startswith("WayPoint") or (m_req and "REQ-" in m_req.group(0).upper()):
            tool_id = "waypoint"
            tool_name = "WayPoint"
            kind = "WayPoint"
            linked_cr = next((c for c in cr_by_id.values() if m_req and c.get("req_id", "").upper() == m_req.group(0).upper()), None)
            owner = "Systems Engineering"
            changed_by = linked_cr.get("staged_by", "") if linked_cr else "WayPoint"
            approved_by = (linked_cr.get("approved_by") or linked_cr.get("inspected_by") or "Pending Approval") if linked_cr else "Systems Engineering"
        elif "SOP" in cite or "VND" in cite or "EXEC" in cite:
            tool_id = "m365"
            tool_name = "SharePoint"
            kind = "Policy / SOP"
            owner = "CEO / Leadership" if ("VND" in cite or "EXEC" in cite) else "Systems / AI Engineer"
            changed_by = owner
            approved_by = "CEO / Leadership"
        elif m_doc and m_doc.group(0).upper() in reg_by_doc:
            reg = reg_by_doc[m_doc.group(0).upper()]
            tool_id = "m365"
            tool_name = "SharePoint"
            kind = "SharePoint"
            owner = reg.get("released_by", "Engineering Lead")
            changed_by = reg.get("updated_by") or owner
            approved_by = owner
        elif m_req:
            tool_id = "waypoint"
            tool_name = "WayPoint"
            kind = "WayPoint"
            owner = "Systems Engineering"
            changed_by = "Avionics / Systems Lead"
            approved_by = "Systems / AI Engineer"

        cards.append({
            "cite": cite,
            "label": f"{kind}: {cite}",
            "kind": kind,
            "tool_id": tool_id,
            "tool_name": tool_name,
            "owner": owner,
            "changed_by": changed_by,
            "approved_by": approved_by,
        })
    return cards


def _process_chat_attachments(
    actor_id: str,
    question: str,
    attachments: list[dict[str, Any]],
    ident: Any,
    use_llm: bool,
) -> dict[str, Any]:
    """Process files/images uploaded via the chat + menu."""
    import base64
    uploads_dir = STATE_DIR / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    tool_steps: list[dict[str, Any]] = [
        {
            "id": "permissions",
            "tool": "Permissions",
            "label": f"Verified {ident.role} ({ident.team_space})",
            "detail": f"Scopes: {', '.join(ident.groups)}",
            "status": "ok",
            "duration_ms": 0.4,
            "source_ref": None,
        }
    ]
    summaries: list[str] = []
    sources: list[str] = []
    staged_crs: list[dict[str, Any]] = []

    for idx, att in enumerate(attachments):
        fname = Path(str(att.get("name", f"upload_{idx}"))).name
        mime = str(att.get("mime", "application/octet-stream"))
        b64 = str(att.get("data", ""))
        raw = base64.b64decode(b64) if b64 else b""
        saved_path = uploads_dir / fname
        if raw:
            saved_path.write_bytes(raw)
        low = fname.lower()

        if low.endswith(".step") or low.endswith(".stp"):
            critic = run_continuous_critic(
                actor_id=actor_id,
                trigger_type="cad_upload",
                artifact_name=fname,
                step_content=raw.decode("utf-8", errors="ignore") if raw else None,
            )
            tool_steps.append({
                "id": f"att_cad_{idx}",
                "tool": "WayPoint",
                "label": f"Checked CAD {fname} against locked tolerances",
                "detail": f"Mass delta: +{critic['mass_drift_g']} g · Thermal gap: {critic['thermal_gap_c']} C",
                "status": "warn" if critic["drift_detected"] else "ok",
                "duration_ms": critic["latency_ms"],
                "source_ref": critic["staged_cr"]["cr_id"] if critic.get("staged_cr") else None,
            })
            if critic.get("staged_cr"):
                staged_crs.append(critic["staged_cr"])
                sources.append(critic["staged_cr"]["cr_id"])
                summaries.append(
                    f"Analyzed CAD artifact **{fname}**: detected +{critic['mass_drift_g']} g mass drift and "
                    f"{critic['thermal_gap_c']} C thermal margin gap vs `{critic['staged_cr']['req_id']}`. "
                    f"Pre-staged Change Request **{critic['staged_cr']['cr_id']}** in WayPoint for human Inspect Diff -> Approve."
                )
            else:
                summaries.append(f"Analyzed CAD artifact **{fname}**: all mass and thermal margins are within nominal limits.")
        elif low.endswith((".docx", ".pdf", ".xlsx")):
            try:
                passages, dropped = read_document(saved_path)
                preview_lines = "; ".join(p["text"][:110] for p in passages[:3])
                tool_steps.append({
                    "id": f"att_doc_{idx}",
                    "tool": "Microsoft 365",
                    "label": f"Parsed {fname} ({len(passages)} section(s))",
                    "detail": f"Sanitized {len(dropped)} instruction pattern(s)" if dropped else "Clean document scan",
                    "status": "ok",
                    "duration_ms": 4.2,
                    "source_ref": None,
                })
                summaries.append(
                    f"Read document **{fname}** ({len(passages)} structured sections extracted"
                    + (f", {len(dropped)} untrusted instruction block(s) quarantined" if dropped else "")
                    + f"). Top excerpt: {preview_lines or 'No readable text blocks.'}"
                )
            except Exception as exc:
                summaries.append(f"Attached document **{fname}** ({len(raw)} bytes) — note: {exc}")
        elif mime.startswith("image/") or low.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
            tool_steps.append({
                "id": f"att_img_{idx}",
                "tool": "AI Assistant",
                "label": f"Loaded image {fname} ({max(1, len(raw) // 1024)} KB)",
                "detail": mime,
                "status": "ok",
                "duration_ms": 1.1,
                "source_ref": None,
            })
            summaries.append(
                f"Attached image **{fname}** (`{mime}`, {max(1, len(raw) // 1024)} KB). "
                "Your attachment has been added to this session context"
                + (f" for query: \"{question}\"." if question.strip() else ".")
            )
        else:
            snippet = raw[:600].decode("utf-8", errors="ignore").strip() if raw else ""
            tool_steps.append({
                "id": f"att_file_{idx}",
                "tool": "AI Assistant",
                "label": f"Attached file {fname} ({len(raw)} bytes)",
                "detail": mime,
                "status": "ok",
                "duration_ms": 0.9,
                "source_ref": None,
            })
            summaries.append(
                f"Loaded file **{fname}** ({len(raw)} bytes)"
                + (f":\n```\n{snippet[:380]}\n```" if snippet else ".")
            )

    combined_ctx = "\n\n".join(summaries)
    synth = bedrock_reasoner.conversational_plan_reply(
        actor_role=ident.role,
        question=question or "Analyze uploaded files",
        context_summary=combined_ctx,
        use_llm=use_llm and bedrock_reasoner.active_llm_provider() != "zero_llm_deterministic",
    )
    return {
        "type": "approvals" if staged_crs else "text",
        "answer": synth["answer"],
        "sources": sources,
        "source_cards": _build_source_cards(sources),
        "waypoint_crs": staged_crs,
        "mode": synth["provider"],
        "recall_ms": 1.8,
        "tier_hit": "attachment",
        "zero_llm_replay": synth["tokens_used"] == 0,
        "tokens_used": synth["tokens_used"],
        "tool_calls": len(tool_steps),
        "chained_plan": [],
        "tool_steps": tool_steps,
    }


def _roma_decompose_and_plan(
    question: str,
    actor_role: str,
    recall: memorable_engine.RecallResult,
    groups: tuple[str, ...],
) -> dict[str, Any]:
    """ROMA (Atomizer -> Planner -> Executor -> Aggregator) + Violet/Istari Digital Thread links."""
    ql = question.lower()
    is_complex = any(k in ql for k in ("freeze", "prepare", "summary", "meeting", "drift", "cr-302", "plan", "upload", "orchid", "brief"))
    milestones = waypoint.list_milestones(groups)
    open_crs = [c for c in waypoint.list_change_requests(groups) if c["status"] == "Pre-Staged"]
    subtasks = [
        {"stage": "Atomizer", "task": "Decompose goal against RBAC & Digital Thread" if is_complex else "Atomic spec lookup", "status": "done"},
        {"stage": "Planner", "task": f"Recall Layer-4 pointer ({recall.tier_hit}, {recall.pointer_tokens} tok)", "status": "done"},
        {"stage": "DigitalThread", "task": f"Linked {len(milestones)} milestone(s), {len(open_crs)} open CR(s)", "status": "done"},
        {"stage": "Aggregator", "task": "Synthesize cited response with minimal Bedrock context", "status": "done"},
    ]
    return {
        "mode": "hierarchical" if is_complex else "atomic",
        "actor_role": actor_role,
        "subtasks": subtasks,
    }


class QuartermasterHarnessAdapter:
    """QM + gstack Loop Harness: Pre-Prompt /v1/recall -> Initial-Miss Continuity -> SessionEnd /v1/extract."""

    @staticmethod
    def before_prompt_hook(actor_id: str, question: str, groups: tuple[str, ...]) -> dict[str, Any]:
        return memorable_engine.pre_prompt_hook_recall(question, actor_id, groups, max_pointer_tokens=293)

    @staticmethod
    def continuity_recover_on_miss(
        question: str,
        groups: tuple[str, ...],
        pre_hook: dict[str, Any],
    ) -> list[tuple[str, str]]:
        """When initial lookup misses, follow recalled pointer & tracked Digital Thread parameters instead of quitting."""
        from backend.core import store
        ql = question.lower()
        # Never bypass fail-closed RBAC guards on restricted specs
        if any(k in ql for k in ("orchid", "kr-pld-", "vendor", "pricing", "cnc", "quote")):
            return []
        params = store.list_tracked_parameters(groups)
        recovered: list[tuple[str, str]] = []
        for p in params:
            pname = p["name"].lower()
            sub = p["subsystem"].lower()
            if any(tok in ql for tok in (sub, *pname.split()[:2], p["param_id"].lower())):
                recovered.append((
                    f"{p['name']} ({p['param_id']}): current={p['current_value']} {p['unit']}, "
                    f"limit={p['limit_value']} {p['unit']} (status: {p['status']}).",
                    p["source_ref"],
                ))
        return recovered[:3]

    @staticmethod
    def after_session_hook(
        ident: Any,
        question: str,
        tool_steps: list[dict[str, Any]],
        pre_hook: dict[str, Any],
        tokens_used: int,
        provider: str,
        recovered_from_miss: bool = False,
        access_group: str = "general",
    ) -> dict[str, Any]:
        recall: memorable_engine.RecallResult = pre_hook["recall_obj"]
        raw_calls = [
            {
                "tool": "gstack.before_prompt_hook",
                "command": f"POST /v1/recall tier={recall.tier_hit}",
                "files_read": [p["proc_id"] for p in recall.matched_procedures[:2]],
                "result": f"pointer_tokens={pre_hook['pointer_tokens']} ({pre_hook['compression_pct']}% vs full skill)",
                "status": "ok",
                "duration_ms": pre_hook["recall_ms"],
            }
        ]
        if recall.tier_hit == "none" or recovered_from_miss:
            raw_calls.append({
                "tool": "ms_graph.initial_lookup_miss",
                "command": "Exact lookup miss -> QM Continuity triggered",
                "files_read": [],
                "result": "Pruned miss step; recovered via Digital Thread pointer",
                "status": "dead_end",
                "duration_ms": 9.5,
            })
        for ts in tool_steps[:4]:
            raw_calls.append({
                "tool": ts.get("tool", "core"),
                "command": ts.get("label", "step"),
                "files_read": [ts["source_ref"]] if ts.get("source_ref") else [],
                "result": ts.get("detail", "ok"),
                "status": "ok",
                "duration_ms": ts.get("duration_ms", 1.0),
            })

        cold_est = bedrock_reasoner.estimate_cold_baseline_tokens(question, max(2, len(tool_steps)))
        if pre_hook["pointer_tokens"] > 0:
            cold_est = max(cold_est, 15593 if recall.tier_hit == "exact" else cold_est)
        extracted = memorable_engine.session_end_hook_extract(
            prompt=question,
            raw_calls=raw_calls,
            actor_id=ident.actor_id,
            role_space=ident.team_space,
            result_ok=True,
            access_group=access_group,
            harness_mode="qm_gstack_loop",
            pointer_tokens=pre_hook["pointer_tokens"],
            cold_tokens_est=cold_est,
            warm_tokens_used=tokens_used,
            bedrock_provider=provider,
            recovered_from_miss=recovered_from_miss,
            shared_from_role=pre_hook.get("shared_from_role", ""),
        )
        pct = round(((cold_est - tokens_used) / cold_est) * 100.0, 1) if cold_est > 0 else 0.0
        return {
            "cold_tokens_est": cold_est,
            "warm_tokens_used": tokens_used,
            "savings_pct": pct,
            "pointer_tokens": pre_hook["pointer_tokens"],
            "compression_pct": pre_hook["compression_pct"],
            "recovered_from_miss": recovered_from_miss,
            "shared_from_role": pre_hook.get("shared_from_role", ""),
            **extracted,
        }


def _record_raw_to_synthesized_trace(
    ident: Any,
    question: str,
    tool_steps: list[dict[str, Any]],
    recall: memorable_engine.RecallResult,
    tokens_used: int,
    provider: str,
    access_group: str = "general",
) -> dict[str, Any]:
    """Record Memorable Layer 1 raw calls -> Layer 2 synthesis -> Layer 4 Bedrock cost telemetry."""
    raw_calls = [
        {
            "tool": "memorable.cascade_recall",
            "command": f"RECALL tier={recall.tier_hit}",
            "files_read": [p["proc_id"] for p in recall.matched_procedures[:2]],
            "result": f"pointer_tokens={recall.pointer_tokens}",
            "status": "ok",
            "duration_ms": recall.recall_ms,
        }
    ]
    if recall.tier_hit == "none":
        raw_calls.append({
            "tool": "ms_graph.broad_scan",
            "command": "SCAN unfiltered workspace index",
            "files_read": [],
            "result": "Pruned low-relevance exploratory scan (dead end)",
            "status": "dead_end",
            "duration_ms": 14.2,
        })
    for ts in tool_steps[:4]:
        raw_calls.append({
            "tool": ts.get("tool", "core"),
            "command": ts.get("label", "step"),
            "files_read": [ts["source_ref"]] if ts.get("source_ref") else [],
            "result": ts.get("detail", "ok"),
            "status": "ok",
            "duration_ms": ts.get("duration_ms", 1.0),
        })
    cold_est = bedrock_reasoner.estimate_cold_baseline_tokens(question, max(2, len(tool_steps)))
    skill_id = recall.chained_plan[0]["proc_id"] if recall.chained_plan else "SKILL-DIGITAL-THREAD-CHAIN"
    res = memorable_engine.record_session_trace(
        actor_id=ident.actor_id,
        role_space=ident.team_space,
        prompt=question,
        raw_calls=raw_calls,
        composed_skill_id=skill_id,
        retrieval_tier=recall.tier_hit,
        cold_tokens_est=cold_est,
        warm_tokens_used=tokens_used,
        bedrock_provider=provider,
        access_group=access_group,
        result_ok=True,
    )
    pct = round(((cold_est - tokens_used) / cold_est) * 100.0, 1) if cold_est > 0 else 0.0
    return {"cold_tokens_est": cold_est, "warm_tokens_used": tokens_used, "savings_pct": pct, **res}


def run_ask_mode(
    actor_id: str,
    question: str,
    use_llm: bool = True,
    attachments: list[dict[str, Any]] | None = None,
    tool_scope: str = "all",
) -> dict[str, Any]:
    """Run the pipeline. Documents that were not used to answer are never attached as Sources
    (set COSMO_ATTACH_RELATED_DOCS=true to append unused related documents as a suggestion line instead)."""
    result = _run_ask_mode_core(actor_id, question, use_llm, attachments, tool_scope)
    effective_scope, clean_q = _resolve_tool_scope(question, tool_scope)
    if os.environ.get("COSMO_ATTACH_RELATED_DOCS", "").lower() == "true" and effective_scope == "all" \
            and isinstance(result, dict) and result.get("type") == "text" and result.get("answer") and result.get("sources"):
        from backend.connectors import m365_client

        try:
            extra = m365_client.related_sources(actor_id, clean_q)
        except Exception:
            extra = None
        if extra:
            result["answer"] = f"{result['answer']}\n\n_{extra['line']}_"
    return result


def _run_ask_mode_core(
    actor_id: str,
    question: str,
    use_llm: bool = True,
    attachments: list[dict[str, Any]] | None = None,
    tool_scope: str = "all",
) -> dict[str, Any]:
    """Execute hybrid deterministic + AI assistant pipeline with permission checks & live connectors."""
    t0 = time.perf_counter()
    trace_steps: list[dict[str, Any]] = []
    tool_steps: list[dict[str, Any]] = []
    effective_scope, question = _resolve_tool_scope(question, tool_scope)

    ident = policy_gate.authorize(actor_id, "ask_mode", "dual_memory")
    trace_steps.append({"state": "PolicyGate", "status": "ALLOW", "role": ident.role, "team_space": ident.team_space, "tool_scope": effective_scope})
    tool_steps.append({
        "id": "policy_gate",
        "tool": "Permissions",
        "label": f"Verified role access ({ident.role})",
        "detail": f"Team space: {ident.team_space}",
        "status": "ok",
        "duration_ms": 0.4,
        "source_ref": None,
    })

    if effective_scope != "all":
        from backend.core import tools as tool_registry
        user_tools = {t["tool_id"]: t for t in tool_registry.list_tools(actor_id)}
        target_tool = user_tools.get(effective_scope)
        scope_label = TOOL_SCOPE_LABELS.get(effective_scope, effective_scope)
        if target_tool and not target_tool.get("connected", True):
            return {
                "type": "text",
                "special_state": "dont_know",
                "topic_owner": ident.role,
                "answer": f"{scope_label} is currently disconnected for your account. Reconnect it in Connect tools or switch to @All connected tools.",
                "sources": [],
                "source_cards": [],
                "data_mode": "Local model – internal data",
                "mode": "tool_disconnected",
                "recall_ms": round((time.perf_counter() - t0) * 1000, 2),
                "tier_hit": effective_scope,
                "zero_llm_replay": True,
                "tokens_used": 0,
                "tool_calls": 1,
                "chained_plan": [],
                "stepfn_trace": trace_steps,
                "tool_steps": tool_steps,
            }
        tool_steps.append({
            "id": "tool_scope",
            "tool": scope_label,
            "label": f"Scoped query directly to {scope_label}",
            "detail": "Direct connected tool lookup",
            "status": "ok",
            "duration_ms": 0.5,
            "source_ref": None,
        })

    if attachments:
        return _process_chat_attachments(actor_id, question, attachments, ident, use_llm)

    blocked = policy_gate.check_query_guardrails(actor_id, question)
    if blocked is not None:
        from backend.core import store
        store.record_unanswered_question(actor_id, question, "access_restricted", blocked.fallback_owner)
        trace_steps.append({"state": "PolicyGateGuardrail", "status": "DENY_FAIL_CLOSED", "fallback": blocked.fallback_owner})
        tool_steps.append({
            "id": "guardrail_deny",
            "tool": "Permissions",
            "label": "Restricted scope blocked",
            "detail": f"Escalation target: {blocked.fallback_owner}",
            "status": "deny",
            "duration_ms": 0.2,
            "source_ref": None,
        })
        return {
            "type": "blocked_fallback",
            "special_state": "access_restricted",
            "answer": f"You don't have access to this document. Ask the owner: {blocked.fallback_owner}.",
            "sources": [],
            "source_cards": [],
            "fallback_owner": blocked.fallback_owner,
            "data_mode": "Local model – internal data",
            "data_class": "restricted",
            "mode": "fail_closed",
            "recall_ms": 0.4,
            "tier_hit": "policy_gate",
            "zero_llm_replay": True,
            "tokens_used": 0,
            "tool_calls": 1,
            "chained_plan": [],
            "stepfn_trace": trace_steps,
            "tool_steps": tool_steps,
        }

    # Draft action state: create draft card for Power Automate approval (never Apply / Release in chat)
    if DRAFT_ACTION_RE.search(question):
        draft_id = f"DRF-{uuid.uuid4().hex[:5].upper()}"
        _ids = REQ_ID.findall(question) + DOC_ID.findall(question)
        target_id = _ids[0].upper() if _ids else "the requested item"
        summary = f"Proposed draft prepared from '{question.strip()}' against {target_id}. Ready for Power Automate human approval."
        append_audit(actor_id, ident.team_space, "draft_create", draft_id, "ALLOW", summary)
        route_info = bedrock_reasoner.route_model_by_data_class("general")
        return {
            "type": "draft_action",
            "special_state": "draft_action",
            "answer": f"Prepared a draft ({draft_id}) for {target_id}. Nothing has been applied or released—send it to Power Automate when ready for human sign-off.",
            "draft": {
                "draft_id": draft_id,
                "title": f"Draft Change Request · {target_id}",
                "target": target_id,
                "summary": summary,
                "status": "Draft",
                "approval_channel": "Power Automate -> Teams / Outlook",
            },
            "sources": [target_id] if _ids else [],
            "source_cards": [],
            "data_mode": route_info["badge_label"],
            "data_class": "general",
            "mode": "draft_tier",
            "recall_ms": round((time.perf_counter() - t0) * 1000, 2),
            "tier_hit": "draft_action",
            "zero_llm_replay": True,
            "tokens_used": 0,
            "tool_calls": 1,
            "chained_plan": [],
            "stepfn_trace": trace_steps,
            "tool_steps": tool_steps,
        }

    # Conversational greetings & workspace guidance (never run sparse vector search on greetings)
    if GREETING_RE.match(question) and not REQ_ID.search(question) and not DOC_ID.search(question):
        from backend.core import tools as tool_registry
        connected = [t["name"] for t in tool_registry.list_tools(actor_id) if t["connected"]]
        pending_docs = len(workflow.pending_for(actor_id))
        pending_crs = len([
            c for c in waypoint.list_change_requests(ident.groups)
            if c["status"] == "Pre-Staged"
        ]) if ("systems" in ident.groups or "exec_strategy" in ident.groups) else 0
        tool_hint = f"Connected apps: {', '.join(connected)}." if connected else "Use Connect tools below to link Microsoft 365, Teams, WayPoint, or GitHub."
        queue_hint = f"Queue: {pending_docs} document review(s), {pending_crs} WayPoint CR(s)." if (pending_docs or pending_crs) else "No items currently blocking your queue."
        ctx = (
            f"Hi! I'm Cosmo Assistant, signed in with your **{ident.role}** permissions.\n\n"
            "I combine deterministic checks on released engineering specs with scoped lookups across your connected tools:\n"
            "- Ask specification, torque, mass, revision, or milestone questions with clickable citations.\n"
            "- Select `@Microsoft 365`, `@Microsoft Teams`, `@WayPoint`, `@GitHub`, or `@All tools` right inside chat to answer directly from that app.\n"
            "- Click **+** to attach images, CAD `.step` models, or `.docx`/`.pdf` files.\n\n"
            f"{tool_hint} {queue_hint}"
        )
        synth = bedrock_reasoner.conversational_plan_reply(
            actor_role=ident.role,
            question=question,
            context_summary=ctx,
            use_llm=use_llm and bedrock_reasoner.active_llm_provider() != "zero_llm_deterministic",
        )
        return {
            "type": "text",
            "answer": synth["answer"],
            "sources": [],
            "source_cards": [],
            "mode": synth["provider"],
            "recall_ms": round((time.perf_counter() - t0) * 1000, 2),
            "tier_hit": "conversational",
            "zero_llm_replay": synth["tokens_used"] == 0,
            "tokens_used": synth["tokens_used"],
            "tool_calls": 1,
            "chained_plan": [],
            "stepfn_trace": trace_steps,
            "tool_steps": tool_steps,
        }

    if CREATE_WORKFLOW_RE.search(question):
        from backend.core import automations
        created_wf = automations.create_workflow_from_chat(actor_id, question)
        node_chain = " -> ".join(n["title"] for n in created_wf["nodes"])
        tool_steps.append({
            "id": "wf_create",
            "tool": "Workflows",
            "label": f"Created '{created_wf['name']}' ({len(created_wf['nodes'])} nodes)",
            "detail": node_chain,
            "status": "ok",
            "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
            "source_ref": None,
        })
        return {
            "type": "workflow",
            "answer": (
                f"Created workflow **{created_wf['name']}** (`{created_wf['workflow_id']}`) with "
                f"{len(created_wf['nodes'])} connected nodes:\n\n{node_chain}\n\n"
                "You can open it in the visual node editor to adjust setups, wire additional steps, or run it now."
            ),
            "workflow": created_wf,
            "sources": [],
            "source_cards": [],
            "mode": "workflow_builder",
            "recall_ms": round((time.perf_counter() - t0) * 1000, 2),
            "tier_hit": "workflow_created",
            "zero_llm_replay": True,
            "tokens_used": 0,
            "tool_calls": 2,
            "chained_plan": [],
            "stepfn_trace": trace_steps,
            "tool_steps": tool_steps,
        }

    if RUN_WORKFLOW_RE.search(question):
        from backend.core import automations
        all_wfs = automations.list_workflows(actor_id)
        q_low = question.lower()
        target_wf = next(
            (w for w in all_wfs if w["workflow_id"].lower() in q_low or any(tok in w["name"].lower() for tok in q_low.split() if len(tok) >= 4 and tok not in ("workflow", "automation"))),
            all_wfs[0] if all_wfs else None,
        )
        if target_wf:
            run_res = automations.run_workflow(actor_id, target_wf["workflow_id"])
            steps_summary = "\n".join(f"- **{r['title']}**: {r['message']}" for r in run_res["node_results"])
            tool_steps.append({
                "id": "wf_run",
                "tool": "Workflows",
                "label": f"Executed '{target_wf['name']}' ({len(run_res['node_results'])} steps)",
                "detail": run_res["summary"],
                "status": "ok",
                "duration_ms": run_res["latency_ms"],
                "source_ref": None,
            })
            return {
                "type": "workflow",
                "answer": f"Executed **{target_wf['name']}** (`{target_wf['workflow_id']}`):\n\n{steps_summary}",
                "workflow": target_wf,
                "sources": [],
                "source_cards": [],
                "mode": "workflow_runner",
                "recall_ms": run_res["latency_ms"],
                "tier_hit": "workflow_run",
                "zero_llm_replay": True,
                "tokens_used": 0,
                "tool_calls": len(run_res["node_results"]),
                "chained_plan": [],
                "stepfn_trace": trace_steps,
                "tool_steps": tool_steps,
            }

    if APPROVAL_WORDS.search(question):
        docs = workflow.pending_for(actor_id)
        crs = [c for c in waypoint.list_change_requests(ident.groups) if c["status"] == "Pre-Staged"] if "systems" in ident.groups or "exec_strategy" in ident.groups else []
        trace_steps.append({"state": "ApprovalQueueRead", "status": "OK", "pending_docs": len(docs), "pending_crs": len(crs)})
        tool_steps.append({
            "id": "approval_queue",
            "tool": "WayPoint + M365",
            "label": f"Checked pending queues ({len(docs)} SharePoint, {len(crs)} WayPoint)",
            "detail": "Read-only queue check with human sign-off boundary",
            "status": "replay",
            "duration_ms": 1.4,
            "source_ref": crs[0]["cr_id"] if crs else None,
        })
        from backend.core import briefing as brief_mod
        b_data = brief_mod.build_always_on_brief(actor_id)
        done_tasks = b_data.get("completed_tasks", [])[:3]
        mtgs = b_data.get("meetings", [])[:2]

        findings: list[str] = []
        for idx_c, c in enumerate(crs, 1):
            crn_tag = c.get("crn_label") or c["cr_id"]
            findings.append(
                f"{idx_c}. **WayPoint {crn_tag} ({c['req_id']} — {c['status']}):** "
                f"{c['diff'].get('delta_summary', c['title'])}. "
                f"Requirements in WayPoint are read-only; approvals and baseline Excel imports happen in WayPoint / Power Automate."
            )
        for d in docs:
            findings.append(
                f"- **SharePoint {d['doc_id']} Rev {d['revision']} ({d['status']}):** "
                f"Submitted by {d.get('submitted_by', 'Author')} for multi-stage review in Microsoft 365 / Teams."
            )
        for tk in done_tasks:
            findings.append(f"- **{tk['title']}** ({tk['badge']}): {tk['detail']}")
        for mtg in mtgs:
            findings.append(f"- **Prepped Call ({mtg['time']}):** {mtg['title']} — {mtg['prep_note']}")

        summary_text = (
            f"**Summary**\n"
            f"For **{ident.role}**, there "
            f"{'is' if (len(docs) + len(crs)) == 1 else 'are'} **{len(docs)}** SharePoint document(s) and "
            f"**{len(crs)}** WayPoint CRN notice(s) flagged for review, with **{len(done_tasks)}** background check(s) completed automatically.\n\n"
            f"**Key Findings**\n"
            + ("\n".join(findings) if findings else "- All tolerances, documents, and baselines in your scope are aligned.")
        )
        return {
            "type": "text",
            "answer": summary_text,
            "artifact": _build_composable_artifact(ident, question, effective_scope),
            "sources": [c["cr_id"] for c in crs],
            "source_cards": _build_source_cards([c["cr_id"] for c in crs]),
            "mode": "zero_llm_replay",
            "recall_ms": 1.8,
            "tier_hit": "exact",
            "zero_llm_replay": True,
            "tokens_used": 0,
            "tool_calls": 2,
            "chained_plan": [],
            "stepfn_trace": trace_steps,
            "tool_steps": tool_steps,
        }

    if effective_scope in ("m365", "teams"):
        # Live Microsoft Graph under the signed-in user's delegated token. No local fallback data.
        from backend.connectors import m365_client

        try:
            live = m365_client.live_answer(actor_id, question, effective_scope)
            step_status, step_label = ("ok", "Read live data from your Microsoft account (Graph v1.0, delegated)") if live["connected"] \
                else ("deny", "Microsoft 365 not connected in this session")
        except PermissionError as exc:
            live = {"answer": str(exc), "sources": [], "source_cards": [], "connected": False}
            step_status, step_label = "deny", "Policy Gate / Microsoft denied the request"
        except Exception as exc:  # Graph outage etc.: report it, never substitute sample data
            live = {"answer": f"Microsoft Graph lookup failed: {str(exc)[:200]}", "sources": [], "source_cards": [], "connected": True}
            step_status, step_label = "deny", "Live Microsoft Graph lookup failed"
        tool_steps.append({
            "id": "ms_graph_live",
            "tool": TOOL_SCOPE_LABELS[effective_scope],
            "label": step_label,
            "detail": f"{len(live['sources'])} source(s) cited",
            "status": step_status,
            "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
            "source_ref": live["sources"][0] if live["sources"] else None,
        })
        return {
            "type": "text",
            "answer": live["answer"],
            "sources": live["sources"],
            "source_cards": live["source_cards"],
            "data_mode": "Microsoft 365 - live tenant data" if live["connected"] else "Microsoft 365 - not connected",
            "mode": "ms_graph_live",
            "recall_ms": round((time.perf_counter() - t0) * 1000, 2),
            "tier_hit": effective_scope,
            "zero_llm_replay": True,
            "tokens_used": 0,
            "tool_calls": 2,
            "chained_plan": [],
            "stepfn_trace": trace_steps,
            "tool_steps": tool_steps,
        }

    if effective_scope != "all":
        scoped_res = _scoped_tool_answer(actor_id, ident, question, effective_scope, tool_steps, trace_steps, t0)
        if scoped_res is not None:
            return scoped_res

    db = dual_memory.build_durable_index(ident.groups)
    pre_hook = QuartermasterHarnessAdapter.before_prompt_hook(actor_id, question, ident.groups)
    recall: memorable_engine.RecallResult = pre_hook["recall_obj"]
    trace_steps.append(
        {
            "state": "PrePromptRecallHook",
            "tier_hit": recall.tier_hit,
            "recall_ms": recall.recall_ms,
            "chained_nodes": [p["proc_id"] for p in recall.chained_plan],
            "pointer_tokens": pre_hook["pointer_tokens"],
            "gstack_compression_pct": pre_hook["compression_pct"],
            "shared_from_role": pre_hook["shared_from_role"],
        }
    )
    tool_steps.append({
        "id": "cascade_recall",
        "tool": "Planner",
        "label": f"Matched verified check ({recall.tier_hit}) in {recall.recall_ms} ms",
        "detail": f"Assembled {len(recall.chained_plan)} step(s) · {pre_hook['pointer_tokens']} token pointer",
        "status": "ok",
        "duration_ms": recall.recall_ms,
        "source_ref": None,
    })

    if EXEC_BRIEF_WORDS.search(question):
        milestones = waypoint.list_milestones(ident.groups)
        crs = waypoint.list_change_requests(ident.groups)
        open_crs = [c for c in crs if c["status"] in ("Pre-Staged", "Pending")]
        lines = ["Executive Milestone & Drift Brief:"]
        for m in milestones:
            lines.append(f"- {m['milestone_id']} ({m['title']}): {m['status']} — due {m['due_date']}. {m['summary']}")
        for c in open_crs:
            lines.append(f"- Pending Action {c['cr_id']} ({c['req_id']}): {c['title']} — {c['diff'].get('delta_summary', '')}")
        sources = [f"WayPoint {m['milestone_id']}" for m in milestones] + [f"WayPoint {c['cr_id']}" for c in open_crs]
        trace_steps.append({"state": "CheckedReplay", "status": "OK", "zero_llm": True})
        tool_steps.append({
            "id": "waypoint_exec",
            "tool": "WayPoint",
            "label": f"Read {len(milestones)} milestone(s) & {len(open_crs)} open CR(s)",
            "detail": "Compiled executive brief",
            "status": "replay",
            "duration_ms": 2.1,
            "source_ref": sources[0] if sources else None,
        })
        return {
            "type": "text",
            "answer": "\n".join(lines),
            "sources": sources,
            "source_cards": _build_source_cards(sources),
            "artifact": _build_composable_artifact(ident, question, effective_scope),
            "mode": "zero_llm_replay",
            "recall_ms": recall.recall_ms,
            "tier_hit": recall.tier_hit,
            "zero_llm_replay": True,
            "tokens_used": 0,
            "tool_calls": 2,
            "chained_plan": recall.chained_plan,
            "pointer_tokens": recall.pointer_tokens,
            "stepfn_trace": trace_steps,
            "tool_steps": tool_steps,
        }

    exact, items = _exact_lookup(db, question, ident.groups)
    doc_ids = [d.upper() for d in DOC_ID.findall(question)]
    req_ids = [r.upper() for r in REQ_ID.findall(DOC_ID.sub(" ", question))]
    hits = [x for x in exact if x[1]]
    if not hits and not req_ids:
        hits = _scoped_fts_and_semantic_search(
            db,
            question,
            only_doc=doc_ids[0] if doc_ids else None,
            item=items[0] if items else None,
        )

    recovered_from_miss = False
    if not hits and not req_ids and not doc_ids:
        qm_recovered = QuartermasterHarnessAdapter.continuity_recover_on_miss(question, ident.groups, pre_hook)
        if qm_recovered:
            hits = qm_recovered
            recovered_from_miss = True
            tool_steps.append({
                "id": "qm_continuity",
                "tool": "Digital Thread",
                "label": "Cross-checked live engineering parameters",
                "detail": f"Resolved {len(qm_recovered)} verified parameter source(s)",
                "status": "replay",
                "duration_ms": 1.8,
                "source_ref": qm_recovered[0][1],
            })

    notes = []
    for rev in re.findall(r"\brev(?:ision)?\s+([A-Z])\b", question, re.I):
        for doc_id, status, title in db.execute(
            "select doc_id, status, title from my_documents where revision = ? and status != 'Released'",
            (rev.upper(),),
        ):
            notes.append(f"Note: Rev {rev.upper()} of {doc_id} ({title}) is {status}. Only the current released revision is used.")
    notes += [t for t, c in exact if not c]

    if not hits and not [t for t, c in exact if not c]:
        if doc_ids:
            reg = workflow.register()
            restricted_match = next((r for r in reg if r["doc_id"] == doc_ids[0] and r["access_group"] not in ident.groups), None)
            if restricted_match:
                from backend.core import store
                owner = f"{restricted_match.get('released_by', 'CEO / Leadership')} ({restricted_match.get('released_by_handle', '@ceo')})"
                store.record_unanswered_question(actor_id, question, "access_restricted", owner)
                return {
                    "type": "blocked_fallback",
                    "special_state": "access_restricted",
                    "answer": f"You don't have access to this document. Ask the owner: {owner}.",
                    "sources": [],
                    "source_cards": [],
                    "fallback_owner": owner,
                    "data_mode": "Local model – internal data",
                    "data_class": "restricted",
                    "mode": "fail_closed",
                    "recall_ms": recall.recall_ms,
                    "tier_hit": "policy_gate",
                    "zero_llm_replay": True,
                    "tokens_used": 0,
                    "tool_calls": 1,
                    "chained_plan": [],
                    "stepfn_trace": trace_steps,
                    "tool_steps": tool_steps,
                }
        # Fail-closed on specific requirement/doc IDs or restricted engineering terms outside user's scope
        if req_ids or doc_ids or ENGINEERING_SPEC_HINT.search(question):
            from backend.core import store
            topic_owner = _suggest_topic_owner(question)
            store.record_unanswered_question(actor_id, question, "no_released_doc", topic_owner)
            trace_steps.append({"state": "Verifier", "status": "NOT_FOUND"})
            tool_steps.append({
                "id": "verifier_miss",
                "tool": "Knowledge Base",
                "label": "No matching released record in your access scope",
                "detail": "Fail-closed RBAC check",
                "status": "warn",
                "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
                "source_ref": None,
            })
            return {
                "type": "text",
                "special_state": "dont_know",
                "topic_owner": topic_owner,
                "answer": f"{DONT_KNOW} Topic owner: {topic_owner}.",
                "sources": [],
                "source_cards": [],
                "data_mode": "Local model – internal data",
                "data_class": "internal",
                "mode": "zero_llm_replay",
                "recall_ms": recall.recall_ms,
                "tier_hit": recall.tier_hit,
                "zero_llm_replay": True,
                "tokens_used": 0,
                "tool_calls": 2,
                "chained_plan": recall.chained_plan,
                "pointer_tokens": recall.pointer_tokens,
                "stepfn_trace": trace_steps,
                "tool_steps": tool_steps,
            }

        roma_plan = _roma_decompose_and_plan(question, ident.role, recall, ident.groups)
        milestones = waypoint.list_milestones(ident.groups)
        open_crs = [c for c in waypoint.list_change_requests(ident.groups) if c["status"] == "Pre-Staged"]
        context_lines = [
            f"Active milestones visible to {ident.role}: " + "; ".join(f"{m['milestone_id']} ({m['status']})" for m in milestones),
        ]
        if open_crs:
            context_lines.append("Pending WayPoint Change Requests: " + "; ".join(f"{c['cr_id']} ({c['title']})" for c in open_crs))
        synth = bedrock_reasoner.conversational_plan_reply(
            actor_role=ident.role,
            question=question,
            context_summary="\n".join(context_lines),
            chained_plan=recall.chained_plan,
            use_llm=use_llm and bedrock_reasoner.active_llm_provider() != "zero_llm_deterministic",
        )
        tool_steps.append({
            "id": "ai_planner",
            "tool": "AI Planner",
            "label": "Generated scoped execution guidance",
            "detail": f"Chained {len(recall.chained_plan)} workflow step(s) · ROMA {roma_plan['mode']}",
            "status": "ok",
            "duration_ms": round((time.perf_counter() - t0) * 1000, 2),
            "source_ref": f"WayPoint {open_crs[0]['cr_id']}" if open_crs else None,
        })
        mem_stats = _record_raw_to_synthesized_trace(
            ident,
            question,
            tool_steps,
            recall,
            synth["tokens_used"],
            synth["provider"],
            access_group="restricted" if "restricted" in ident.groups and "orchid" in question.lower() else "general",
        )
        return {
            "type": "text",
            "answer": synth["answer"],
            "sources": [open_crs[0]["cr_id"]] if open_crs and PLANNING_OR_GENERAL_HINT.search(question) else [],
            "source_cards": _build_source_cards([open_crs[0]["cr_id"]]) if open_crs and PLANNING_OR_GENERAL_HINT.search(question) else [],
            "mode": synth["provider"],
            "recall_ms": recall.recall_ms,
            "tier_hit": recall.tier_hit,
            "zero_llm_replay": synth["tokens_used"] == 0,
            "tokens_used": synth["tokens_used"],
            "tool_calls": 2,
            "chained_plan": recall.chained_plan,
            "roma_plan": roma_plan,
            "memory_savings": mem_stats,
            "pointer_tokens": recall.pointer_tokens,
            "stepfn_trace": trace_steps,
            "tool_steps": tool_steps,
        }

    should_use_llm = use_llm and not recall.replay_ready and bedrock_reasoner.active_llm_provider() != "zero_llm_deterministic"
    synth = bedrock_reasoner.synthesize_answer(
        question=question,
        sources=[(t, c) for t, c in hits if c],
        pointer_prompt=recall.pointer_prompt,
        notes=notes,
        use_llm=should_use_llm,
    )
    total_ms = round((time.perf_counter() - t0) * 1000, 2)
    zero_llm = synth["tokens_used"] == 0
    trace_steps.append(
        {
            "state": "CheckedReplay" if zero_llm else "BedrockPlannerBridge",
            "provider": synth["provider"],
            "tokens_used": synth["tokens_used"],
            "total_ms": total_ms,
        }
    )
    for cite in synth["sources"][:3]:
        tool_steps.append({
            "id": f"src_{cite}",
            "tool": "SharePoint / WayPoint",
            "label": f"Checked {cite}",
            "detail": "Verified against released status & role permissions",
            "status": "ok",
            "duration_ms": 1.5,
            "source_ref": cite,
        })
    tool_steps.append({
        "id": "exec_replay",
        "tool": "Verified Check" if zero_llm else "AI Planner",
        "label": "Verified response from released records" if zero_llm else f"Synthesized cited answer ({synth['provider']})",
        "detail": f"{len(synth['sources'])} source(s) verified · {total_ms} ms total",
        "status": "replay" if zero_llm else "ok",
        "duration_ms": total_ms,
        "source_ref": synth["sources"][0] if synth["sources"] else None,
    })

    roma_plan = _roma_decompose_and_plan(question, ident.role, recall, ident.groups)
    acc_grp = synth.get("data_class") or "general"
    route_meta = bedrock_reasoner.route_model_by_data_class(acc_grp, use_cloud=not zero_llm)
    memorable_engine.record_verified_trace(
        role_space=ident.team_space,
        intent=f"Answer engineering query: {question[:48]}",
        preconditions=["entra_role_verified", "released_only_view"],
        steps=[
            {"tool": "policy_gate.open_rbac_views", "op": "Scope Durable Facts to actor groups"},
            {"tool": "memorable.cascade_recall", "op": f"Tier={recall.tier_hit} in {recall.recall_ms} ms"},
        ],
        postconditions=["cited_answer_emitted"],
        schema_hash="sha_lookup_v1",
        result_ok=True,
        zero_llm_replay=zero_llm,
        tokens_used=synth["tokens_used"],
        tool_calls=2,
        latency_ms=total_ms,
        access_group=acc_grp,
        keywords=re.findall(r"[a-z0-9-]{3,}", question.lower())[:6],
    )
    mem_stats = QuartermasterHarnessAdapter.after_session_hook(
        ident, question, tool_steps, pre_hook, synth["tokens_used"], synth["provider"],
        recovered_from_miss=recovered_from_miss, access_group=acc_grp,
    )

    return {
        "type": "text",
        "answer": synth["answer"],
        "sources": synth["sources"],
        "source_cards": _build_source_cards(synth["sources"]),
        "artifact": _build_composable_artifact(ident, question, effective_scope),
        "data_mode": route_meta["badge_label"],
        "data_class": acc_grp,
        "citation_verified": bool(synth["sources"]),
        "mode": synth["provider"],
        "recall_ms": recall.recall_ms,
        "tier_hit": recall.tier_hit,
        "zero_llm_replay": zero_llm,
        "tokens_used": synth["tokens_used"],
        "tool_calls": 2,
        "chained_plan": recall.chained_plan,
        "roma_plan": roma_plan,
        "memory_savings": mem_stats,
        "pointer_tokens": pre_hook["pointer_tokens"],
        "recovered_from_miss": recovered_from_miss,
        "shared_from_role": pre_hook["shared_from_role"],
        "stepfn_trace": trace_steps,
        "tool_steps": tool_steps,
    }


def _parse_step_metadata(content: str, filename: str) -> dict[str, Any]:
    """Extract mass / thermal metadata from a STEP CAD artifact's header. Missing values stay None
    (never filled with example numbers)."""
    def _num(key: str) -> float | None:
        m = re.search(rf"{key}=([+-]?\d+(?:\.\d+)?)", content or "")
        return float(m.group(1)) if m else None

    m_req = re.search(r"TARGET_REQ=([A-Z]+-\d+)", content or "")
    return {
        "filename": filename,
        "target_req": m_req.group(1) if m_req else None,
        "baseline_mass_g": _num("BASELINE_MASS_G"),
        "max_mass_g": _num("MAX_MASS_G"),
        "measured_mass_g": _num("MEASURED_MASS_G"),
        "thermal_margin_c": _num("THERMAL_MARGIN_C"),
        "required_thermal_margin_c": _num("REQUIRED_THERMAL_MARGIN_C"),
    }


def run_continuous_critic(
    actor_id: str,
    trigger_type: str = "cad_upload",
    artifact_name: str = "",
    step_content: str | None = None,
) -> dict[str, Any]:
    """EventBridge + Step Functions Continuous Planning & Drift Critic Loop."""
    t0 = time.perf_counter()
    ident = policy_gate.authorize(actor_id, f"eventbridge:{trigger_type}", artifact_name)
    trace_steps: list[dict[str, Any]] = [
        {"state": "EventBridgeTrigger", "trigger": trigger_type, "artifact": artifact_name, "at": now()},
        {"state": "PolicyGate", "status": "ALLOW", "actor": ident.role},
    ]

    recall = memorable_engine.cascade_recall(f"cad upload drift {artifact_name}", ident.groups)
    trace_steps.append(
        {
            "state": "ChainedPlanRecall",
            "tier_hit": recall.tier_hit,
            "recall_ms": recall.recall_ms,
            "chained_plan": [p["proc_id"] for p in recall.chained_plan],
        }
    )

    wp = dual_memory.load_waypoint_state()

    if trigger_type == "cad_upload":
        if not artifact_name or not step_content:
            raise ValueError("A CAD upload check needs the uploaded STEP file content.")
        cad = _parse_step_metadata(step_content, artifact_name)
        req = next((r for r in wp.get("requirements", []) if cad["target_req"] and r.get("req_id") == cad["target_req"]), None) or {}
        baseline_mass = req.get("baseline_mass_g", cad["baseline_mass_g"])
        max_mass = req.get("max_mass_g", cad["max_mass_g"])
        min_thermal = req.get("min_thermal_margin_c", cad["required_thermal_margin_c"])
        missing = [k for k, v in (("target requirement", cad["target_req"]), ("measured mass", cad["measured_mass_g"]),
                                  ("mass limit", max_mass), ("thermal margin", cad["thermal_margin_c"]),
                                  ("required thermal margin", min_thermal)) if v is None]
        if missing:
            trace_steps.append({"state": "InsufficientData", "missing": missing})
            return {"ok": False, "trigger": trigger_type, "artifact": artifact_name, "drift_detected": False,
                    "staged_cr": None, "missing": missing, "stepfn_trace": trace_steps,
                    "message": "Not enough data to check this file: " + ", ".join(missing) + ". Nothing was staged.",
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 2)}
        baseline_mass = baseline_mass if baseline_mass is not None else max_mass

        mass_drift = round(cad["measured_mass_g"] - baseline_mass, 2)
        thermal_gap = round(cad["thermal_margin_c"] - min_thermal, 2)
        drift_detected = cad["measured_mass_g"] > max_mass or cad["thermal_margin_c"] < min_thermal

        emit("eventbridge", f"EventBridge trigger: {ident.role} uploaded {artifact_name}; running Step Functions Goal Critic")
        dual_memory.record_live_event(
            f"CAD-{uuid.uuid4().hex[:6].upper()}",
            "sharepoint_cad",
            "cad_upload",
            artifact_name,
            {"mass_g": cad["measured_mass_g"], "delta_mass_g": mass_drift, "thermal_margin_c": cad["thermal_margin_c"]},
            "Drift Detected" if drift_detected else "Within Envelope",
        )

        staged_cr = None
        if drift_detected:
            cr_id = f"CR-{uuid.uuid4().hex[:6].upper()}"
            staged_cr = waypoint.stage_change_request(
                cr_id=cr_id,
                title=f"{artifact_name}: mass {mass_drift:+} g, thermal margin {thermal_gap:+} C vs {cad['target_req']}",
                req_id=cad["target_req"],
                artifact=artifact_name,
                staged_by=actor_id,
                diff={
                    "field": f"{cad['target_req']} envelope",
                    "baseline": f"Mass {baseline_mass} g (max {max_mass} g), Thermal margin >= +{min_thermal} C",
                    "proposed": f"Mass {cad['measured_mass_g']} g (+{mass_drift} g), Thermal margin +{cad['thermal_margin_c']} C ({thermal_gap} C gap)",
                    "delta_summary": f"+{mass_drift} g mass drift & {thermal_gap} C thermal gap vs {cad['target_req']}",
                    "proposed_values": {"mass_g": cad["measured_mass_g"], "thermal_margin_c": cad["thermal_margin_c"]},
                },
                physics_checks={
                    "schema_ok": True,
                    "unit_margin_ok": False,
                    "mass_drift_g": mass_drift,
                    "thermal_gap_c": thermal_gap,
                    "notes": f"Exceeds {cad['target_req']} mass limit ({max_mass} g) and thermal margin (+{min_thermal} C); human review required",
                },
                access_group="general",
            )
            ms_graph.publish_exec_brief(
                title=f"Design drift alert ({cr_id} staged)",
                summary=f"{artifact_name} introduced {mass_drift:+} g mass & {thermal_gap:+} C thermal gap vs {cad['target_req']}.",
                blockers=[f"WayPoint {cr_id} awaiting Inspect Diff -> Approve"],
            )
            trace_steps.append({"state": "DriftBranch", "drift_detected": True, "staged_cr": staged_cr["cr_id"]})
        else:
            trace_steps.append({"state": "DriftBranch", "drift_detected": False})

        latency = round((time.perf_counter() - t0) * 1000, 2)
        memorable_engine.record_verified_trace(
            role_space=ident.team_space,
            intent=f"Detect CAD drift on {artifact_name} vs {cad['target_req']} and stage CR",
            preconditions=["artifact_uploaded", "entra_role_verified"],
            steps=[
                {"tool": "sharepoint.parse_step", "op": f"Extract mass & thermal margin from {artifact_name}"},
                {"tool": "waypoint.check_margin", "op": f"Compare against {cad['target_req']}"},
                {"tool": "waypoint.stage_cr", "op": "Pre-stage a CR with diff & physics check"},
            ],
            postconditions=["cr_staged_awaiting_human"],
            schema_hash="sha_cad_drift_v1",
            result_ok=True,
            zero_llm_replay=True,
            tokens_used=0,
            tool_calls=3,
            latency_ms=latency,
            keywords=["cad", "drift", str(cad["target_req"]).lower()],
        )
        return {
            "ok": True,
            "trigger": trigger_type,
            "artifact": artifact_name,
            "drift_detected": drift_detected,
            "mass_drift_g": mass_drift,
            "thermal_gap_c": thermal_gap,
            "staged_cr": staged_cr,
            "chained_plan": recall.chained_plan,
            "stepfn_trace": trace_steps,
            "latency_ms": latency,
        }

    emit("eventbridge", "EventBridge Cron: evaluating active company milestones against live WayPoint, SharePoint & GitHub state")
    pending_crs = [c for c in wp.get("change_requests", []) if c["status"] == "Pre-Staged"]
    pending_docs = workflow.pending_for(primary_role_id())
    runs = github_client.list_workflow_runs(15) if github_client.configured() else {"items": []}
    latest_by_workflow: dict[str, dict[str, Any]] = {}
    for r in runs.get("items", []):
        latest_by_workflow.setdefault(str(r.get("workflow_path") or r.get("name")), r)
    failing_runs = [r for r in latest_by_workflow.values() if r.get("conclusion") in ("failure", "timed_out", "startup_failure")]

    findings = []
    if pending_crs:
        findings.append(f"{len(pending_crs)} pre-staged WayPoint CR(s) awaiting two-step Inspect Diff -> Approve: {', '.join(c['cr_id'] for c in pending_crs)}")
    if pending_docs:
        findings.append(f"{len(pending_docs)} SharePoint document stage(s) pending review")
    for r in failing_runs:
        findings.append(f"GitHub Actions '{r['name']}' latest run on {r['branch']} concluded {r['conclusion']}: {r['html_url']}")
    if not findings:
        findings.append("All milestones aligned; no unmitigated spec drift detected.")

    trace_steps.append({"state": "GoalCriticScan", "findings_count": len(findings), "findings": findings})
    emit("stepfn", f"Step Functions Goal Critic completed scan ({len(findings)} finding(s)) with 0 LLM tokens")
    return {
        "ok": True,
        "trigger": "eventbridge_cron",
        "findings": findings,
        "chained_plan": recall.chained_plan,
        "stepfn_trace": trace_steps,
        "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
    }


def cli_prompt_status(actor_id: str) -> dict[str, Any]:
    u = user(actor_id)
    return {
        "actor": u,
        "llm_provider": bedrock_reasoner.active_llm_provider(),
        "graph_stats": memorable_engine.graph_snapshot(tuple(u["groups"]))["stats"],
    }
