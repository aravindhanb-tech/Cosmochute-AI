"""Shared Session State: what one conversation is currently about.

Every turn reads it and every turn writes it, so natural follow-ups ("explain in more detail", "who was
there?", "the second one", "and tomorrow?", even with rough spelling) resolve against the active context
instead of being treated as brand-new questions.

  entities  recent meetings, Teams threads, GitHub PRs / issues / runs, GitLab MRs / issues / pipelines,
            WayPoint items and documents, newest first (bounded)
  focus     the entities the last answer was about (what "it", "that", "them" point to)
  last      the last turn's tool calls, so "and tomorrow?" re-runs the same lookup with new dates
  turns     a short log (route, tools, intent template) used by the OS-loop model and for training

Stored per conversation (chat session id; a draft chat's client id is aliased to the session id once the
chat is saved). Values come from the caller's own tool results; nothing here grants access to anything:
every follow-up still runs through the same permission checks. Only references are kept (hashed meeting
refs, numbers, ids, titles), never message bodies or file contents.
"""

from __future__ import annotations

import difflib
import json
import re
import time
from typing import Any

from backend.aios.db import LOCK, conn

MAX_ENTITIES = 24
MAX_TURNS = 8
FOCUS_TTL_S = 6 * 3600
_SQL = """create table if not exists aios_session_state (
  state_key text primary key, actor_audit_id text not null, updated_at real not null, state_json text not null)"""
_TURN_SQL = """create table if not exists aios_turns (
  turn_id integer primary key autoincrement, state_key text not null, actor_audit_id text not null, at real not null,
  intent text not null, state_json text not null, decision_json text not null, route text not null, exit_code integer not null,
  citations_ok integer not null default 1, followup integer not null default 0)"""


def key_for(principal: Any, body: dict[str, Any]) -> str:
    sid = str(body.get("session_id") or body.get("conversation_id") or "").strip()
    sid = re.sub(r"[^\w.-]", "", sid)[:80]
    return f"{principal.audit_id}|{sid or 'default'}"


def empty() -> dict[str, Any]:
    return {"entities": [], "focus": [], "last": [], "turns": [], "updated": 0.0}


def load(key: str) -> dict[str, Any]:
    with conn() as c:
        c.execute(_SQL)
        row = c.execute("select state_json from aios_session_state where state_key = ?", (key,)).fetchone()
    try:
        return {**empty(), **json.loads(row[0])} if row else empty()
    except ValueError:
        return empty()


def save(key: str, actor_audit_id: str, state: dict[str, Any]) -> None:
    state["updated"] = time.time()
    with LOCK, conn() as c:
        c.execute(_SQL)
        c.execute("insert or replace into aios_session_state (state_key, actor_audit_id, updated_at, state_json) values (?,?,?,?)",
                  (key, actor_audit_id, state["updated"], json.dumps(state, default=str)))
        c.commit()


def alias(actor_audit_id: str, draft_id: str, session_id: str) -> None:
    """A new chat's first turns ran under the client's draft id; keep that context under the saved chat's id."""
    clean = lambda v: re.sub(r"[^\w.-]", "", str(v))[:80]  # noqa: E731
    src, dst = f"{actor_audit_id}|{clean(draft_id)}", f"{actor_audit_id}|{clean(session_id)}"
    st = load(src)
    if st["entities"] or st["turns"]:
        save(dst, actor_audit_id, st)


# ---------------------------------------------------------------- entity extraction from tool results

def _ent(kind: str, ref: str, title: str, **extra: Any) -> dict[str, Any]:
    return {"kind": kind, "ref": str(ref), "title": str(title or "")[:160], **{k: v for k, v in extra.items() if v not in (None, "", [])}}


def entities_from(tool: str, result: Any) -> list[dict[str, Any]]:
    """Normalized references to what a tool returned (no bodies, no file contents)."""
    if not isinstance(result, dict):
        return []
    out: list[dict[str, Any]] = []
    if tool == "brief.daily_ops":                         # the brief's meetings are what a follow-up refers to
        return entities_from("calendar.meetings", {"meetings": result.get("meetings") or []})
    if tool in ("calendar.meetings", "calendar.bookings", "calendar.meeting_detail", "calendar.get_meeting_details"):
        ms = result.get("meetings") or ([result["meeting"]] if result.get("meeting") else [])
        for m in ms[:10]:
            out.append(_ent("meeting", m.get("ref", ""), m.get("subject", ""), start=m.get("start"), end=m.get("end"),
                            event_id=m.get("event_id"), organizer=(m.get("organizer") or {}).get("name"), teams=bool(m.get("teams_meeting")),
                            attendees=[a.get("name") for a in (m.get("attendees") or [])][:12]))
    elif tool in ("teams.mentions", "teams.messages", "teams.activity"):
        seen = set()
        for m in (result.get("mentions") or result.get("messages") or result.get("items") or [])[:10]:
            where = m.get("where") or m.get("channel") or ""
            if where and where not in seen:
                seen.add(where)
                same = [x for x in (result.get("mentions") or result.get("messages") or result.get("items") or [])
                        if (x.get("where") or x.get("channel") or "") == where]
                said = " ".join(str(x.get("snippet") or x.get("text") or "")[:200]
                                + (" (sent as a table)" if "\n|" in "\n" + str(x.get("body_md") or "") else "") for x in same)[:600]
                out.append(_ent("thread", m.get("ref") or where, where, kind_of=m.get("kind"), last_from=m.get("from"),
                                chat_id=m.get("chat_id"), said=said))
    elif tool in ("teams.chats", "teams.members"):
        for c in (result.get("chats") or result.get("groups") or [])[:10]:
            name = c.get("name") or c.get("where") or ""
            if name:
                out.append(_ent("group", c.get("ref") or name, name, members=[m.get("name") for m in c.get("members") or []][:25],
                                member_count=c.get("member_count") or c.get("count")))
    elif tool in ("people.find", "calendar.free_busy"):
        for x in (result.get("people") or [])[:10]:
            if x.get("email"):
                out.append(_ent("person", x["email"], x.get("name") or x["email"], email=x["email"]))
    elif tool in ("github.list_prs", "github.pr_inspect"):
        for p in (result.get("items") or ([result["pr"]] if result.get("pr") else []))[:10]:
            out.append(_ent("pr", p.get("number"), p.get("title"), provider="github", state=p.get("state"), url=p.get("html_url")))
    elif tool == "github.issue":
        i = result.get("issue") or {}
        if i.get("number"):
            out.append(_ent("pr" if i.get("is_pr") else "issue", i["number"], i.get("title"), provider="github", state=i.get("state"),
                            repo=i.get("repo"), url=i.get("html_url")))
    elif tool == "github.pr_reviews":
        pr = result.get("pr") or {}
        if pr.get("number"):
            out.append(_ent("pr", pr["number"], pr.get("title"), provider="github", state=pr.get("state"), repo=pr.get("repo"),
                            url=pr.get("html_url")))
    elif tool == "github.list_issues":
        for i in (result.get("items") or [])[:10]:
            out.append(_ent("issue", i.get("number"), i.get("title"), provider="github", state=i.get("state"), repo=i.get("repo")))
    elif tool == "github.diagnose":
        if result.get("run_id"):
            out.append(_ent("run", result["run_id"], result.get("title", "CI run"), provider="github"))
        elif result.get("number"):
            out.append(_ent(result.get("kind") or "issue", result["number"], result.get("title", ""), provider="github"))
    elif tool in ("gitlab.list_mrs", "gitlab.mr_inspect"):
        for p in (result.get("items") or ([result["mr"]] if result.get("mr") else []))[:10]:
            out.append(_ent("mr", p.get("number"), p.get("title"), provider="gitlab", state=p.get("state"), url=p.get("html_url")))
    elif tool == "gitlab.list_issues":
        for i in (result.get("items") or [])[:10]:
            out.append(_ent("issue", i.get("number"), i.get("title"), provider="gitlab", state=i.get("state")))
    elif tool == "gitlab.pipelines":
        for p in (result.get("items") or [])[:5]:
            out.append(_ent("pipeline", p.get("id"), p.get("ref") or "pipeline", provider="gitlab", state=p.get("status")))
    elif tool in ("waypoint.search", "waypoint.recent"):
        for r in (result.get("requirements") or [])[:10]:
            if r.get("req_id"):
                out.append(_ent("waypoint", r["req_id"], r.get("title", ""), project=r.get("project")))
        for c in (result.get("change_requests") or [])[:5]:
            out.append(_ent("cr", c.get("crn_id"), f"{c.get('crn_id')} {c.get('change_type', '')}".strip(),
                            requirement=c.get("requirement_id"), project=c.get("project")))
    elif tool == "waypoint.change_requests":
        for c in (result.get("change_requests") or [])[:10]:
            out.append(_ent("cr", c.get("crn_id"), f"{c.get('crn_id')} {c.get('change_type', '')}".strip(),
                            requirement=c.get("requirement_id"), project=c.get("project")))
    elif tool == "waypoint.projects":
        for pr in (result.get("projects") or [])[:10]:
            out.append(_ent("project", pr.get("name"), pr.get("name"), provider="waypoint"))
    elif tool == "waypoint.requirement":
        r = result.get("requirement") or result
        if r.get("req_id"):
            out.append(_ent("waypoint", r["req_id"], r.get("title", "")))
    elif tool == "documents.open_file":
        d = (result.get("brief") or {}).get("document") or {}
        if result.get("found") and d.get("cite"):
            out.append(_ent("document", d["cite"], result.get("filename") or d.get("name") or "", revision=d.get("revision")))
    elif tool == "sharepoint.ask":
        d = result.get("document") or {}
        if result.get("status") == "answered" and d.get("cite"):
            out.append(_ent("document", d["cite"], d.get("name", ""), provider="sharepoint"))
        elif result.get("status") == "listed":
            for f in (result.get("files") or [])[:10]:
                if f.get("cite"):
                    out.append(_ent("document", f["cite"], f.get("name", ""), provider="sharepoint"))
    elif tool == "sharepoint.brief":
        d = result.get("document") or {}
        if d.get("cite"):
            out.append(_ent("document", d["cite"], d.get("title") or d.get("name", ""), revision=d.get("revision")))
    elif tool == "documents":
        for c in result.get("citations") or []:
            cite = getattr(c, "cite", None) or (c.get("cite") if isinstance(c, dict) else None)
            if cite:
                out.append(_ent("document", cite, getattr(c, "title", "") or (c.get("title", "") if isinstance(c, dict) else "")))
    return out


_FAMILY = (("waypoint.", "waypoint"), ("teams.", "teams"), ("people.", "teams"), ("calendar.", "calendar"), ("github.", "github"),
           ("git.changes", "github"), ("gitlab.", "gitlab"), ("index.", "documents"), ("sharepoint.", "documents"),
           ("documents", "documents"), ("notifications.", "notifications"),
           ("brief.daily_ops", "calendar"), ("ops.ci_triage", "gitlab"))       # the brief's subject is today's meetings ("that meeting" follows it)


def family(tool: str) -> str:
    """Which app a tool reads: the unit a conversation's subject is scoped to."""
    return next((f for pre, f in _FAMILY if tool.startswith(pre)), "")


def absorb(state: dict[str, Any], calls: list[tuple[str, dict[str, Any], Any]], q_template: str, route: str) -> dict[str, Any]:
    """Fold one turn's tool calls into the state. `calls` = [(tool, args, result)]."""
    new: list[dict[str, Any]] = []
    fams = [family(t) for t, _a, _r in calls if family(t)]
    active = fams[-1] if fams else ""
    switched = bool(active and active != state.get("active_source"))
    for tool, _args, result in calls:
        new += [{**e, "src": family(tool)} for e in entities_from(tool, result)]
    if switched:
        # a new app is now the subject: nothing from the previous app may answer "that one" / "the latest ones"
        state["active_source"] = active
        state["focus"] = []
        state["last"] = []
    if new:
        keyset = {(e["kind"], e["ref"]) for e in new}
        old = {(e["kind"], e["ref"]): e for e in state["entities"]}
        new = [{**old.get((e["kind"], e["ref"]), {}), **e} for e in new]      # a detail lookup enriches, never forgets
        state["entities"] = (new + [e for e in state["entities"] if (e["kind"], e["ref"]) not in keyset])[:MAX_ENTITIES]
        in_focus = {(f["kind"], f["ref"]) for f in state.get("focus") or []}
        if not (keyset <= in_focus and len(in_focus) > len(keyset)):
            # a drill-down into one item of the current list keeps the list ("the second one" still means the list's second)
            state["focus"] = [{"kind": e["kind"], "ref": e["ref"]} for e in new[:6]]
        state["focus_at"] = time.time()
    for tool, _a, result in calls:          # a file the user opened stays the subject until they move on to something else
        if (tool == "sharepoint.ask" and isinstance(result, dict) and result.get("status") == "answered"
                and (result.get("document") or {}).get("cite")):
            d = result["document"]
            said = " ".join(str(x.get("text") or "") for x in result.get("points") or [])[:2500]
            state["doc_lock"] = {"ref": d["cite"], "name": d.get("name", ""), "at": time.time(),
                                 "topic": f"{q_template} {d.get('name', '')} {said}"[:3000]}   # what was read: decides follow-ups
        elif tool == "documents.open_file" and isinstance(result, dict) and result.get("found") and result.get("brief"):
            d = result["brief"]["document"]
            said = " ".join(str(x.get("text") or x) for x in (result["brief"].get("points") or result["brief"].get("sections") or []))[:2500]
            state["doc_lock"] = {"ref": d["cite"], "name": result.get("filename") or d.get("name", ""), "at": time.time(),
                                 "topic": f"{q_template} {result.get('filename') or d.get('name', '')} {said}"[:3000]}
        elif tool not in ("documents.open_file", "index.answer", "sharepoint.brief", "sharepoint.ask", "documents"):
            state.pop("doc_lock", None)
    lk = state.get("doc_lock") or {}
    if lk.get("ref"):                                      # every document read here, so a later turn can go back to one
        seen = [d for d in state.get("docs_seen") or [] if d.get("ref") != lk["ref"]]
        state["docs_seen"] = (seen + [{"ref": lk["ref"], "name": lk.get("name", "")}])[-8:]
    lookups = [{"tool": t, "args": {k: v for k, v in (a or {}).items() if k in _REPLAYABLE}} for t, a, _ in calls
               if t in _LIST_TOOLS]
    if lookups:
        state["last"] = lookups[:3]
    state["active_source"] = active or state.get("active_source", "")
    state["turns"] = (state["turns"] + [{"intent": q_template[:160], "route": route, "tools": [t for t, _, _ in calls][:6],
                                         "at": round(time.time())}])[-MAX_TURNS:]
    return state


_LIST_TOOLS = {"teams.chats", "calendar.free_busy", "waypoint.search", "waypoint.recent", "waypoint.change_requests",
               "waypoint.projects", "notifications.check", "calendar.meetings", "calendar.bookings", "teams.mentions", "teams.messages", "teams.activity", "github.list_prs",
               "github.list_issues", "gitlab.list_mrs", "gitlab.list_issues", "gitlab.pipelines"}
_REPLAYABLE = {"name", "kind", "people", "duration", "project", "unverified", "verification_status", "recent", "days", "mine",
               "source", "when", "person", "query", "channel", "chat", "state", "booked_by_others", "topic", "attendance"}


def doc_lock(state: dict[str, Any]) -> dict[str, Any] | None:
    lk = state.get("doc_lock")
    return lk if lk and time.time() - float(lk.get("at") or 0) <= FOCUS_TTL_S else None


def focus(state: dict[str, Any]) -> list[dict[str, Any]]:
    if not state.get("focus") or time.time() - float(state.get("focus_at") or 0) > FOCUS_TTL_S:
        return []
    by = {(e["kind"], e["ref"]): e for e in state["entities"]}
    return [by[(f["kind"], f["ref"])] for f in state["focus"] if (f["kind"], f["ref"]) in by]


def compact(state: dict[str, Any]) -> dict[str, Any]:
    """What the OS-loop model sees: references only, bounded."""
    return {"focus": [{k: e[k] for k in ("kind", "ref", "title", "start", "organizer", "provider", "state") if k in e}
                      for e in focus(state)],
            "recent": [{k: e[k] for k in ("kind", "ref", "title") if k in e} for e in state.get("entities", [])[:10]],
            "last_lookup": state.get("last", []), "turns": [{k: t[k] for k in ("route", "tools")} for t in state.get("turns", [])[-4:]]}


# ---------------------------------------------------------------- follow-up resolution (deterministic)

_FOLLOW = re.compile(
    r"\b(explain\w*|expla\w*|detail\w*|detial\w*|elaborat\w*|expand|deeper|more|in\s?mo\b|summar\w*|agenda|notes?|minutes|"
    r"attend\w*|participants?|invitees?|who\s+(?:was|were|is|are|joined|came)|body|description|link|join|recording|files?|"
    r"attachments?|it|that|this|those|them|these|first|second|third|1st|2nd|3rd|last\s+one|other\s+one|latest|same|again|"
    r"what\s+about|tell\s+me|status|why|diff|changes|checks|ci|pipeline|failing|failed|fix)\b", re.I)
_ORD = {"first": 0, "1st": 0, "one": 0, "second": 1, "2nd": 1, "two": 1, "third": 2, "3rd": 2, "three": 2}
_NEW_TARGET = re.compile(r"\b(?:REQ-\d{3,}|[A-Z]{2,6}-[A-Z]{2,6}-\d{3,}|CRN?-\d{2,}|PR\s*#?\d+|MR\s*!?\d+|![0-9]+|#\d+)\b|"
                         r"\b(spec|specification|according to|released|sharepoint|waypoint|github|gitlab|pull requests|merge requests|"
                         r"mentions|messages|calendar|meetings)\b", re.I)


_CONDENSE = re.compile(
    r"^\s*(?:(?:ok(?:ay)?|so|and|now|then|just|please|can\s+you|could\s+you|pls)[\s,]+)*"
    r"(?:briefly|brief(?:er)?|be\s+brief|summari[sz]e(?:\s+(?:it|that|this|them|those|these|the\s+above|all\s+(?:of\s+)?(?:it|that)))?|"
    r"(?:give\s+(?:me\s+)?)?(?:a\s+|the\s+)?(?:short(?:er)?|quick|brief|one[-\s]line)\s+(?:summary|version|recap|overview|answer)|"
    r"(?:a\s+)?summary|in\s+(?:short|brief|a\s+nutshell)|tl;?\s?dr|recap|key\s+points|main\s+points|the\s+gist|gist|shorter|"
    r"short\s+version|make\s+it\s+short(?:er)?|keep\s+it\s+short|sum\s+(?:it|that|this)\s+up|in\s+a\s+few\s+(?:words|lines))"
    r"(?:\s+(?:please|pls|thanks))?\s*[?.!]*\s*$", re.I)


def is_condense(q: str) -> bool:
    """"briefly" / "summarize" / "in short?": the same answer, shorter. Names no new source or item."""
    return bool(_CONDENSE.match(q or ""))


_SNAP = re.compile(r"\b(?:screen\s?shot|screen\s?grab|snapshot|capture)\b", re.I)
_PERSON_BACK = re.compile(r"\b(?:he|she|him|her|his|they|them)\b", re.I)
_LATEST = re.compile(r"\b(?:latest|newest|most\s+recent|recent\s+ones?|new\s+ones?)\b", re.I)


def is_followup(q: str, state: dict[str, Any]) -> bool:
    """A turn that names no new target and points back at what the conversation is about."""
    if not focus(state):
        return False
    text = (q or "").strip()
    words = re.findall(r"[\w'-]+", text)
    if not words:
        return False
    if _NEW_TARGET.search(text) and not _mentions_focus(text, state):
        return False
    if not (bool(_FOLLOW.search(text)) or len(words) <= 6 or bool(_fuzzy_follow(words))):
        return False
    if names_other_document(text, state):
        return False                                    # "the simulator system again": back to an earlier document, not this one
    if (_PERSON_BACK.search(text) or _SNAP.search(text)) and any(e.get("last_from") or e.get("kind") == "person" for e in focus(state)):
        return True                                     # "what did he ask me?" right after a list of who messaged you
    d = topic_decision(text, state)
    return d.continues or len(d.new_terms) < 2          # two or more new subjects: a new question, whatever words it uses


def names_other_document(q: str, state: dict[str, Any]) -> bool:
    """The question uses words from the title of a document read earlier here, and not from the one now open."""
    from backend.aios.ml import context

    terms = context.content_terms(q)
    current = str((doc_lock(state) or {}).get("ref") or next((e.get("ref") for e in focus(state) if e.get("kind") == "document"), ""))
    cur_name = next((d.get("name", "") for d in state.get("docs_seen") or [] if d.get("ref") == current), "")
    cur = set(context.content_terms(cur_name))
    for d in state.get("docs_seen") or []:
        if d.get("ref") == current:
            continue
        hit = [t for t in terms if context._known(t, set(context.content_terms(d.get("name", ""))))]
        if hit and not any(context._known(t, cur) for t in hit):
            return True
    return False


def context_texts(state: dict[str, Any]) -> list[str]:
    """What this conversation has covered: the items on screen, the last questions, the document being read."""
    out = [" ".join(str(e.get(k) or "") for k in ("title", "ref", "last_from", "said")) for e in focus(state)]
    out += [str(t.get("intent") or "") for t in (state.get("turns") or [])[-3:]]
    lk = doc_lock(state)
    if lk:
        out.append(str(lk.get("topic") or lk.get("name") or ""))
    return [x for x in out if x.strip()]


def topic_decision(q: str, state: dict[str, Any]) -> Any:
    from backend.aios.ml import context

    return context.decide(q, context_texts(state))


_BACK = re.compile(r"\b(it|that|this|those|them|these|the\s+[\w-]+\s+one|first|second|third|1st|2nd|3rd|last\s+one|other\s+one|same)\b", re.I)
_STOP = {"the", "and", "with", "about", "meeting", "meetings", "call", "sync", "review", "who", "what", "when", "attended", "one"}


def refers_back(q: str, state: dict[str, Any]) -> bool:
    """The turn points at something already in this conversation ("that one", "the thermal one", "the second")."""
    items = focus(state)
    if not items:
        return False
    if _BACK.search(q or ""):
        return True
    words = {w for w in re.findall(r"[a-z0-9]{4,}", (q or "").lower())} - _STOP
    return any(w in (e.get("title") or "").lower() for e in items for w in words)


def _fuzzy_follow(words: list[str]) -> list[str]:
    vocab = ["explain", "detail", "details", "detailed", "elaborate", "agenda", "attendees", "summary", "summarize", "more"]
    return [w for w in words if len(w) >= 4 and difflib.get_close_matches(w.lower(), vocab, n=1, cutoff=0.75)]


def _mentions_focus(text: str, state: dict[str, Any]) -> bool:
    t = text.lower()
    return any(str(e.get("ref", "")).lower() in t or (e.get("title") and e["title"].lower() in t) for e in focus(state))


def pick(q: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """'the second one' / 'the lunch' / 'that PR' -> the matching focus entities (all when nothing narrows it)."""
    t = (q or "").lower()
    for w, i in sorted(_ORD.items(), key=lambda kv: kv[0] in ("one", "two", "three")):   # "the second one" -> second
        if w in ("one", "two", "three") and not re.search(rf"\b(?:number|no\.?|#)\s*{w}\b", t):
            continue
        if re.search(rf"\b{w}\b", t) and i < len(items) and not re.search(rf"\b{w}\b\s+(?:day|week|month)", t):
            return [items[i]]
    if re.search(r"\b(last one|latest|most recent)\b", t) and items:
        return [items[0]]
    people = [e for e in items if e.get("last_from")]
    if (_PERSON_BACK.search(t) or _SNAP.search(t)) and people:
        named = [e for e in people if any(n.lower() in t for n in str(e["last_from"]).split() if len(n) > 2)]
        if named:
            return named[:1]
        from backend.aios.ml import rerank                  # "what did he ask me to confirm?": the chat that says it

        ranked = rerank.rerank(q, [f"{e['last_from']}: {e.get('said', '')}" for e in people], top_k=1)
        return [people[ranked[0][0]]] if ranked and ranked[0][1] > 0 else people[:1]
    words = {w for w in re.findall(r"[a-z0-9]{3,}", t)} - {"the", "and", "that", "this", "explain", "detail", "more", "about", "meeting"}
    scored = [(sum(1 for w in words if w in (e.get("title") or "").lower()), e) for e in items]
    best = max((s for s, _ in scored), default=0)
    if best:
        return [e for s, e in scored if s == best]
    return items


def followup_steps(q: str, state: dict[str, Any], step_cls: Any, time_args: dict[str, Any] | None = None) -> list[Any]:
    """Tool calls that answer a follow-up from the active context (deterministic; used when the OS-loop model
    is not configured or its decision fails validation)."""
    if time_args and state.get("last"):
        # "and tomorrow?" / "what about last week?": the same lookup with new dates
        return [step_cls(s["tool"], {**s["args"], **time_args}, "follow-up: same lookup, new dates") for s in state["last"]]
    if _LATEST.search(q or "") and state.get("last"):
        # "and the latest ones?": the same lookup on the current app, newest first
        out = []
        for st in state["last"]:
            args = dict(st["args"])
            if st["tool"] in ("waypoint.search", "github.list_issues"):
                args["recent"] = True
            out.append(step_cls(st["tool"], args, "follow-up: the same lookup, newest first"))
        return out
    items = pick(q, focus(state))
    steps = []
    for e in items[:3]:
        k = e["kind"]
        if k == "meeting" and e.get("event_id"):
            steps.append(step_cls("calendar.get_meeting_details", {"event_id": e["event_id"]},
                                  f"follow-up about the meeting “{e.get('title', '')}”"))
        elif k == "meeting":
            steps.append(step_cls("calendar.meeting_detail", {"ref": e["ref"], "start": e.get("start") or "", "query": e.get("title", "")},
                                  f"follow-up about the meeting “{e.get('title', '')}”"))
        elif k == "pr" and e.get("provider") == "github":
            steps.append(step_cls("github.pr_inspect", {"number": int(e["ref"])}, f"follow-up about PR #{e['ref']}"))
        elif k == "mr":
            steps.append(step_cls("gitlab.mr_inspect", {"number": int(e["ref"])}, f"follow-up about MR !{e['ref']}"))
        elif k == "issue" and e.get("provider") == "github":
            steps.append(step_cls("github.diagnose", {"number": int(e["ref"]), "kind": "issue"}, f"follow-up about issue #{e['ref']}"))
        elif k == "issue" and e.get("provider") == "gitlab":
            steps.append(step_cls("gitlab.list_issues", {"number": int(e["ref"])}, f"follow-up about issue #{e['ref']}"))
        elif k == "run":
            steps.append(step_cls("github.diagnose", {"run_id": int(e["ref"])}, "follow-up about the CI run"))
        elif k == "pipeline":
            steps.append(step_cls("gitlab.pipelines", {"pipeline_id": int(e["ref"])}, "follow-up about the pipeline"))
        elif k == "waypoint":
            steps.append(step_cls("waypoint.requirement", {"req_id": e["ref"]}, f"follow-up about {e['ref']}"))
        elif k == "document" and str(e.get("ref") or "").startswith("m365:"):   # a SharePoint / OneDrive file: read it live again
            steps.append(step_cls("sharepoint.ask", {"cite": e["ref"], "question": q[:300]},
                                  f"follow-up about {e.get('title') or 'the document'}"))
        elif k == "document":
            steps.append(step_cls("documents.open_file", {"cite": e["ref"], "filename": e.get("title", ""), "focus": q[:300]},
                                  f"follow-up about {e.get('title') or 'the document'}"))
        elif k == "group":
            steps.append(step_cls("teams.chats", {"name": e.get("title", ""), "posts": True}, f"follow-up about {e.get('title', '')}"))
        elif k == "person":
            steps.append(step_cls("calendar.free_busy", {"people": [e["ref"]]}, f"follow-up about {e.get('title', '')}"))
        elif k == "cr" and e.get("requirement"):
            steps.append(step_cls("waypoint.requirement", {"req_id": e["requirement"]}, f"follow-up about {e.get('title', '')}"))
        elif k == "project" and e.get("provider") == "waypoint":
            steps.append(step_cls("waypoint.search", {"project": e["ref"]}, f"follow-up about the project {e['ref']}"))
        elif k == "thread" and e.get("last_from") and re.search(r"\b1:1\b|\bchat with\b", e.get("title", ""), re.I):
            steps.append(step_cls("teams.messages", {"days": 14, "person": e["last_from"]},
                                  f"follow-up about your chat with {e['last_from']}"))
        elif k == "thread":
            who = next((st["args"].get("person") for st in state.get("last") or [] if st.get("tool") == "teams.messages"
                        and st.get("args", {}).get("person")), "")
            steps.append(step_cls("teams.messages", {"days": 14, "channel": e.get("title", ""), **({"person": who} if who else {})},
                                  f"follow-up about {e.get('title', '')}" + (f" from {who}" if who else "")))
    return steps


# ---------------------------------------------------------------- turn log (OS-loop trajectories for training)

def record_turn(key: str, actor_audit_id: str, intent: str, state_view: dict[str, Any], decision: dict[str, Any], route: str,
                exit_code: int, citations_ok: bool = True, followup: bool = False) -> None:
    from backend.aios.procedural_memory import store as pm_store

    if pm_store.get_mode() != "on":
        return            # learning off: nothing about this turn is kept for training
    with LOCK, conn() as c:
        c.execute(_TURN_SQL)
        c.execute("""insert into aios_turns (state_key, actor_audit_id, at, intent, state_json, decision_json, route, exit_code,
                     citations_ok, followup) values (?,?,?,?,?,?,?,?,?,?)""",
                  (key, actor_audit_id, time.time(), intent[:300], json.dumps(state_view, default=str)[:8000],
                   json.dumps(decision, default=str)[:4000], route, int(exit_code), int(citations_ok), int(followup)))
        c.commit()


def turns(limit: int = 20000) -> list[dict[str, Any]]:
    with conn() as c:
        c.execute(_TURN_SQL)
        return [dict(r) for r in c.execute("select * from aios_turns order by state_key, turn_id limit ?", (limit,)).fetchall()]
