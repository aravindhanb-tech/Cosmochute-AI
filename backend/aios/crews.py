"""Agent crews: inside each app, a small group of specialist agents that work on the same turn, one after another.

No generative model: each agent is a deterministic function over what the app returned, and every extra read goes
through the same gate, under the person's own credentials, so it shows in the activity list and the trace.

  documents  Retriever (sharepoint.ask)  -> Reranker (ml.rerank)      -> Citation checker  -> Explainer (In short)
  teams      Reader (teams.*)            -> Entity extractor          -> Identity resolver -> Linker (WayPoint, GitLab)
  calendar   Reader (calendar.*)         -> Entity extractor          -> Prep linker (WayPoint, GitLab, documents named)
  gitlab     Reader (ops.ci_triage)      -> Risk scorer (Isolation Forest) -> Owner resolver (RapidFuzz)
  prep       Attendee reader (teams.messages per attendee) -> Ask spotter (what they asked you, still unanswered)
             -> Document finder (SharePoint files on the meeting's topic, listed, not read) -> Work linker (their open MRs)

The documents and GitLab crews run inside their own tools / workflows (they order and score before anything is
written); this module runs the Teams and calendar crews after the readers and records every crew's work."""

from __future__ import annotations

import time
from typing import Any

from backend.aios import observability as obs

CREWS: dict[str, list[str]] = {
    "documents": ["Retriever", "Reranker", "Citation checker", "Explainer"],
    "teams": ["Reader", "Entity extractor", "Identity resolver", "Linker"],
    "calendar": ["Reader", "Entity extractor", "Prep linker"],
    "gitlab": ["Reader", "Risk scorer", "Owner resolver"],
    "prep": ["Attendee reader", "Ask spotter", "Document finder", "Work linker"],
}
_READERS = {"teams.messages": "teams", "teams.mentions": "teams", "teams.chats": "teams",
            "calendar.meetings": "calendar", "calendar.meeting_detail": "calendar"}
MAX_LINKS = 3


def log(comp: Any, crew: str, agent: str, did: str, ms: float = 0.0, **extra: Any) -> None:
    entry = {"crew": crew, "agent": agent, "did": did, "ms": round(ms, 1), **extra}
    getattr(comp, "crew_log", []).append(entry)


def _texts(tool: str, res: dict[str, Any]) -> list[tuple[str, str, str]]:
    """(who, text, html) for every message or meeting the reader returned."""
    out: list[tuple[str, str, str]] = []
    if tool in ("teams.messages", "teams.mentions"):
        for m in (res.get("messages") or res.get("mentions") or [])[:40]:
            out.append((str(m.get("from") or ""), str(m.get("snippet") or m.get("text") or ""), str(m.get("html") or "")))
    elif tool == "teams.chats":
        for c in (res.get("chats") or [])[:20]:
            last = c.get("last") or {}
            out.append((str(last.get("from") or ""), f"{c.get('name') or ''}: {last.get('snippet') or ''}", ""))
    elif tool == "calendar.meetings":
        for e in (res.get("meetings") or [])[:20]:
            out.append((str(e.get("organizer") or ""), f"{e.get('subject') or ''}. {e.get('preview') or e.get('body_preview') or ''}", ""))
    elif tool == "calendar.meeting_detail":
        e = res.get("meeting") or {}
        out.append((str(e.get("organizer") or ""), f"{e.get('subject') or ''}. {res.get('agenda') or e.get('body_preview') or ''}", ""))
    return out


def run(r: Any, q: str) -> None:
    """After the readers: extract, resolve and link, adding one short "Linked" section when something connects."""
    from backend.aios import capabilities
    from backend.aios.ml import entities as ent

    done = [(t, a, res) for t, a, res in getattr(r, "calls", []) if t in _READERS and isinstance(res, dict)]
    if not done:
        return
    usable = capabilities.usable_tools(r.principal)
    for crew in dict.fromkeys(_READERS[t] for t, _, _ in done):
        rows = [x for t, _, res in done if _READERS[t] == crew for x in _texts(t, res)]
        log(r.comp, crew, "Reader", f"read {len(rows)} {'messages' if crew == 'teams' else 'meetings'}")
        if not rows:
            continue
        with obs.span(f"crew.{crew}", obs.AGENT, crew__agents=",".join(CREWS[crew])):
            t0 = time.perf_counter()
            found: list[tuple[str, Any]] = []
            for who, text, html in rows:
                found += [(who, e) for e in ent.extract(text, html)]
            reqs = list(dict.fromkeys(e.text.upper() for _, e in found if e.kind == "requirement"))[:MAX_LINKS]
            mrs = list(dict.fromkeys(int(e.text) for _, e in found if e.kind == "merge_request" and e.text.isdigit()))[:MAX_LINKS]
            files = list(dict.fromkeys(e.text for _, e in found if e.kind == "file"))[:MAX_LINKS]
            people = list(dict.fromkeys(e.text for _, e in found if e.kind in ("person", "mention")))
            log(r.comp, crew, "Entity extractor", f"found {len(reqs)} requirement ids, {len(mrs)} merge requests, "
                f"{len(files)} files, {len(people)} names", (time.perf_counter() - t0) * 1000, backend=ent.backend())
            links: list[str] = []
            t1 = time.perf_counter()
            for rid in reqs:
                if "waypoint.requirement" not in usable:
                    break
                out = r.call(_step("waypoint.requirement", {"req_id": rid}, f"{crew} crew: {rid} is named in what you read"), q)
                item = ((out.get("result") or {}).get("requirement") if out.get("status") == "ok" else None) or {}
                if item:
                    links.append(f"**{rid}** {item.get('title', '')}" + (f" ({item['status']})" if item.get("status") else "") + " · WayPoint")
            mr_items: list[dict[str, Any]] = []
            if (mrs or (reqs and crew == "teams")) and "gitlab.list_mrs" in usable:   # only when the talk is about engineering work
                out = r.call(_step("gitlab.list_mrs", {}, f"{crew} crew: merge requests named in what you read"), q)
                mr_items = ((out.get("result") or {}).get("items") or []) if out.get("status") == "ok" else []
            for n in mrs:
                m = next((x for x in mr_items if x.get("number") == n), None)
                if m:
                    ci = f", CI {m['ci']}" if m.get("ci") else ""
                    links.append(f"[!{n} {m.get('title', '')}]({m.get('html_url') or ''}) ({m.get('state', '')}{ci}) · GitLab")
            role = "Linker" if crew == "teams" else "Prep linker"
            if crew == "teams" and mr_items:
                authors = [{"name": str(m.get("author") or ""), "mr": m} for m in mr_items if m.get("author")]
                senders = list(dict.fromkeys(w for w, _, _ in rows if w))
                ids = []
                for s in senders[:10]:
                    res = ent.resolve(s, authors)
                    if res.status == "match" and res.best:
                        m = res.best["mr"]
                        ids.append(f"{s} also wrote [!{m.get('number')} {m.get('title', '')}]({m.get('html_url') or ''}) in GitLab")
                log(r.comp, crew, "Identity resolver", f"matched {len(ids)} of {len(senders)} people to GitLab authors",
                    backend="RapidFuzz")
                links += ids[:MAX_LINKS]
            if files:
                links += [f"{f} (ask me about it and I'll read it)" for f in files]
            log(r.comp, crew, role, f"linked {len(links)} items", (time.perf_counter() - t1) * 1000)
            if links:
                head = "**Linked from these messages**" if crew == "teams" else "**To prepare, from these meetings**"
                r.comp.sections.append("\n".join([head] + [f"- {x}" for x in links[:6]]))


def _step(tool: str, args: dict[str, Any], why: str) -> Any:
    from backend.aios.agent import Step

    return Step(tool, args, why)


def document_crew(comp: Any, question: str, points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reranker + citation checker over passages already read: best first, only passages with a citation number."""
    from backend.aios.ml import rerank

    t0 = time.perf_counter()
    cited = [p for p in points if isinstance(p.get("n"), int) and p.get("text")]
    log(comp, "documents", "Retriever", f"read {len(points)} passages")
    if len(cited) < len(points):
        log(comp, "documents", "Citation checker", f"dropped {len(points) - len(cited)} passages without a citation")
    else:
        log(comp, "documents", "Citation checker", "every passage carries its document citation")
    if len(cited) <= 1:
        return cited or points
    with obs.span("crew.documents.rerank", obs.RETRIEVER, ml__model=rerank.model().name, ml__passages=len(cited)):
        order = rerank.rerank(question, [p["text"] for p in cited])
    log(comp, "documents", "Reranker", f"ordered {len(cited)} passages by relevance", (time.perf_counter() - t0) * 1000,
        backend=rerank.model().name)
    return [cited[i] for i, _ in order]


def summary(comp: Any) -> list[dict[str, Any]]:
    return list(getattr(comp, "crew_log", []))



# ---------------------------------------------------------------- meeting prep pack

import re  # noqa: E402

_PREP = re.compile(r"\b(?:prepare|prep|get\s+ready|brief\s+me|ready\s+for)\b", re.I)
_ASK = re.compile(r"\?\s*$|\b(?:can|could|would)\s+you\b|\bplease\b|\bconfirm\b|\breview\b|\bsend\s+(?:me|over)\b|"
                  r"\bby\s+(?:today|tomorrow|eod|monday|tuesday|wednesday|thursday|friday)\b", re.I)
_GENERIC = {"meeting", "meet", "call", "sync", "catchup", "catch", "weekly", "daily", "standup", "stand", "review", "discussion",
            "chat", "update", "updates", "session", "touch", "base", "check", "connect", "team", "teams", "with", "and", "the"}
MAX_PEOPLE = 3


def prep_pack(r: Any, q: str) -> None:
    """'Prepare me for the meeting': beyond the invite, what the people in it have been saying to you, what they're
    waiting on from you, the files on its topic, and their open work. Every read goes through the gate as you."""
    if not _PREP.search(q or ""):
        return
    det = next((res for t, _a, res in getattr(r, "calls", []) if t in ("calendar.meeting_detail", "calendar.get_meeting_details")
                and isinstance(res, dict) and res.get("meeting")), None)
    if not det:
        return
    from backend.aios import capabilities
    from backend.aios.ml import context, entities as ent

    e = det["meeting"]
    usable = capabilities.usable_tools(r.principal)
    me = (getattr(r.comp, "me", "") or "").lower()
    org = e.get("organizer") or {}
    people = [{"name": org.get("name", ""), "email": org.get("email", "")}] if not e.get("you_organized") else []
    people += [a for a in e.get("attendees") or [] if a.get("response") != "declined"]
    seen, who = set(), []
    for a in people:
        key = (a.get("email") or a.get("name") or "").lower()
        if key and key != me and key not in seen and a.get("type") != "resource":
            seen.add(key)
            who.append(a)
    sections: list[str] = []
    with obs.span("crew.prep", obs.AGENT, crew__agents=",".join(CREWS["prep"])):
        t0 = time.perf_counter()
        recent, asks = [], []
        if "teams.messages" in usable:
            for a in who[:MAX_PEOPLE]:
                name = a.get("name") or a.get("email")
                out = r.call(_step("teams.messages", {"person": name, "days": 14}, f"prep: recent messages with {name}"), q)
                msgs = ((out.get("result") or {}).get("messages") or []) if out.get("status") == "ok" else []
                mine = [m for m in msgs if ent.resolve(str(m.get("from") or ""), [{"name": name}]).status == "match"]
                mine = [m for m in mine if str(m.get("snippet") or "").strip() and not str(m.get("snippet")).startswith("[")]
                if mine:
                    m = mine[0]
                    link = f" · [Open in Teams]({m['web_url']})" if m.get("web_url") else ""
                    recent.append(f"**{m.get('from')}** · {r.comp.when(m.get('when'))} — “{str(m['snippet'])[:160]}”{link}")
                    ask = next((x for x in mine[:3] if _ASK.search(str(x["snippet"]))), None)   # their last few messages
                    if ask:
                        alink = f" · [Open in Teams]({ask['web_url']})" if ask.get("web_url") else ""
                        asks.append(f"**{ask.get('from')}** asked: “{str(ask['snippet'])[:160]}”{alink}")
        log(r.comp, "prep", "Attendee reader", f"read recent messages with {min(len(who), MAX_PEOPLE)} attendees",
            (time.perf_counter() - t0) * 1000)
        log(r.comp, "prep", "Ask spotter", f"found {len(asks)} open asks")
        if asks:
            sections.append("**Waiting on you**\n" + "\n".join(f"- {x}" for x in asks[:3]))
        if recent:
            sections.append("**Recent with the people in it**\n" + "\n".join(f"- {x}" for x in recent[:MAX_PEOPLE]))

        t1 = time.perf_counter()
        topic = [w for w in context.content_terms(f"{e.get('subject') or ''} {det.get('agenda') or ''}"[:400])
                 if w.lower() not in _GENERIC and not any(w.lower() in (p.get("name") or "").lower().split() for p in who)][:6]
        files: list[str] = []
        named = {str(a.get("name") or "").lower() for a in det.get("attachments") or []}
        if topic and "sharepoint.ask" in usable:
            out = r.call(_step("sharepoint.ask", {"question": " ".join(topic), "list": True},
                               f"prep: files on the meeting's topic ({' '.join(topic[:3])})"), q)
            res = out.get("result") or {} if out.get("status") == "ok" else {}
            for f in (res.get("files") or [])[:3] if res.get("status") == "listed" else []:
                if str(f.get("name") or "").lower() not in named:
                    files.append(f"[{f['name']}]({f['web_url']})" if f.get("web_url") else str(f.get("name")))
        log(r.comp, "prep", "Document finder", f"listed {len(files)} files on “{' '.join(topic[:3])}”" if topic else
            "no topic words in the invite to search on", (time.perf_counter() - t1) * 1000)
        if files:
            sections.append("**Files that may come up** (ask me about one and I'll read it)\n" + "\n".join(f"- {x}" for x in files))

        work = []
        if "gitlab.list_mrs" in usable and who:
            out = r.call(_step("gitlab.list_mrs", {}, "prep: open merge requests by the people in the meeting"), q)
            items = ((out.get("result") or {}).get("items") or []) if out.get("status") == "ok" else []
            for a in who[:8]:
                for m in items:
                    if m.get("author") and ent.resolve(str(m["author"]), [{"name": a.get("name") or ""}]).status == "match":
                        work.append(f"**{a.get('name')}**: [!{m.get('number')} {m.get('title', '')}]({m.get('html_url') or ''})"
                                    + (f" (CI {m['ci']})" if m.get("ci") else ""))
        log(r.comp, "prep", "Work linker", f"linked {len(work)} open merge requests")
        if work:
            sections.append("**Their open work**\n" + "\n".join(f"- {x}" for x in work[:4]))
    if sections:
        r.comp.sections.append("**Prep pack**\n\n" + "\n\n".join(sections))
    else:
        r.comp.notes.append("Nothing else to prepare from Teams, SharePoint or GitLab for this meeting.")
