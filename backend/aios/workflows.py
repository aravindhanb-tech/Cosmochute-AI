"""Workflow handlers behind the gate. Each takes (ctx, args) and returns a JSON-able dict.

READ    teams_activity, calendar_bookings, sharepoint_brief, released_answer, github_list_prs,
        github_list_issues, github_pr_inspect, github_diagnose, waypoint_requirement, ontology_impact
DRAFT   github_draft_fix_pr, waypoint_draft_cr, teams_prepare_card
WRITE   previews/commits for github_merge_pr, sharepoint_publish_revision, waypoint_approve_cr,
        teams_post_channel_update (committed only by gate.approve_and_commit)

Rules applied everywhere: delegated token only; missing Graph scope -> clean skip; text from tools is
scanned by `untrusted`. There are no Cosmo roles: each source enforces its own permission under the
signed-in account, and Cosmo's own index/ontology show only items whose mirrored source access list
contains one of the caller's Entra principal ids (fail-closed).
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
import urllib.parse
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from backend.aios import acl as acl_mod, citations, index, model_router, ontology, untrusted
from backend.aios.citations import Citation
from backend.aios.db import LOCK, conn
from backend.aios.identity import Principal, visible
from backend.core.store import append_audit, now


@dataclass
class Ctx:
    actor_id: str
    principal: Principal
    provenance: str


class Skipped(ValueError):
    """A source was skipped cleanly (missing scope, not connected, denied)."""


# ---------------------------------------------------------------- Microsoft helpers

def _ms():
    from backend.connectors import m365_client, ms_oauth

    return m365_client, ms_oauth


def _require_ms(actor_id: str) -> None:
    _, ms_oauth = _ms()
    if not ms_oauth.is_connected(actor_id):
        raise Skipped("Microsoft is not connected in this session. Sign in with Microsoft.")


def _has_cap(actor_id: str, cap: str) -> bool:
    _, ms_oauth = _ms()
    return bool(ms_oauth.capabilities(ms_oauth.current_session(actor_id).get("scopes", [])).get(cap))


def _skip_msg(cap: str) -> str:
    _, ms_oauth = _ms()
    return f"Skipped: your Microsoft token has no {' / '.join(ms_oauth.CAPABILITIES[cap][:2])} permission."


def _graph(actor_id: str, path: str, method: str = "GET", body: dict | None = None) -> dict[str, Any]:
    _, ms_oauth = _ms()
    return ms_oauth.graph(actor_id, method, path, body)


def _safe(fn: Callable[[], Any], skipped: list[str], label: str) -> Any:
    _, ms_oauth = _ms()
    try:
        return fn()
    except ms_oauth.GraphError as e:
        skipped.append(f"{label}: Microsoft returned {e.status} {e.code or ''}".strip())
    except PermissionError as e:
        skipped.append(f"{label}: {e}")
    return None


def _me(actor_id: str) -> dict[str, str]:
    r = _graph(actor_id, "/me?$select=id,displayName,userPrincipalName,mail")
    return {"id": r.get("id", ""), "upn": (r.get("userPrincipalName") or r.get("mail") or "").lower()}


def _since(days: int) -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=max(1, min(int(days or 7), 31)))


def _ts(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")[:32])
    except ValueError:
        return None


def _who(frm: dict[str, Any] | None) -> tuple[str, str]:
    u = (frm or {}).get("user") or {}
    app = (frm or {}).get("application") or {}
    return (u.get("displayName") or app.get("displayName") or "Unknown sender"), (u.get("id") or "")


def _mentions_me(msg: dict[str, Any], me_id: str) -> bool:
    return any(((m.get("mentioned") or {}).get("user") or {}).get("id") == me_id for m in msg.get("mentions") or [])


# ---------------------------------------------------------------- READ: Teams activity

def teams_activity(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Who messaged you (your chats) and who @mentioned you (chats + channels) in the last N days."""
    _require_ms(ctx.actor_id)
    _, ms_oauth = _ms()
    since = _since(args.get("days", 7))
    skipped: list[str] = []
    me = _me(ctx.actor_id)
    messaged: list[dict[str, Any]] = []
    mentions: list[dict[str, Any]] = []
    scanned: list[untrusted.Untrusted] = []

    def add_mention(where: str, msg: dict[str, Any], url: str) -> None:
        who, _ = _who(msg.get("from"))
        u = untrusted.scan(ms_oauth.html_to_text((msg.get("body") or {}).get("content", "")), f"teams:{where}")
        scanned.append(u)
        mentions.append({"from": who, "where": where, "when": msg.get("createdDateTime"), "text": u.text[:400],
                         "flags": u.flags, "web_url": msg.get("webUrl") or url})
        ontology.reconcile_teams_message(where, {"id": msg.get("id"), "text": u.text, "created": msg.get("createdDateTime"),
                                                 "web_url": msg.get("webUrl")}, acl=[f"user:{ctx.principal.oid}"])

    # 1. Your chats (1:1, group, meeting chats): who messaged you last.
    chats: list[dict[str, Any]] = []
    if _has_cap(ctx.actor_id, "chats"):
        res = _safe(lambda: _graph(ctx.actor_id, "/me/chats?$expand=lastMessagePreview&$top=50"), skipped, "Chats")
        chats = (res or {}).get("value", [])
        for ch in chats:
            lm = ch.get("lastMessagePreview") or {}
            when = _ts(lm.get("createdDateTime"))
            who, who_id = _who(lm.get("from"))
            if not when or when < since or lm.get("isDeleted") or (who_id and who_id == me["id"]):
                continue
            u = untrusted.scan(ms_oauth.html_to_text((lm.get("body") or {}).get("content", "")), "teams:chat")
            scanned.append(u)
            messaged.append({"from": who, "chat_type": ch.get("chatType"), "topic": ch.get("topic") or "",
                             "when": lm.get("createdDateTime"), "preview": u.text[:300], "flags": u.flags,
                             "web_url": ch.get("webUrl") or ""})
        messaged.sort(key=lambda m: m["when"] or "", reverse=True)
    else:
        skipped.append(f"Chats: {_skip_msg('chats')}")

    # 2. @mentions inside your recent chats.
    if chats and _has_cap(ctx.actor_id, "chat_messages"):
        recent = sorted(chats, key=lambda c: ((c.get("lastMessagePreview") or {}).get("createdDateTime") or ""), reverse=True)
        for ch in recent[: int(args.get("max_chats", 8))]:
            cid = ms_oauth.graph_id(ch.get("id", ""), "chat id")
            res = _safe(lambda cid=cid: _graph(ctx.actor_id, f"/chats/{cid}/messages?$top=20"), skipped, "Chat messages")
            for m in (res or {}).get("value", []):
                t = _ts(m.get("createdDateTime"))
                if t and t >= since and _mentions_me(m, me["id"]):
                    add_mention(ch.get("topic") or ch.get("chatType") or "chat", m, ch.get("webUrl") or "")
    elif chats:
        skipped.append(f"Chat mentions: {_skip_msg('chat_messages')}")

    # 3. @mentions in channels of teams you joined.
    if _has_cap(ctx.actor_id, "teams") and _has_cap(ctx.actor_id, "channel_messages") and _has_cap(ctx.actor_id, "channels"):
        teams = (_safe(lambda: _graph(ctx.actor_id, "/me/joinedTeams?$select=id,displayName"), skipped, "Teams") or {}).get("value", [])
        for t in teams[: int(args.get("max_teams", 5))]:
            tid = ms_oauth.graph_id(t["id"], "team id")
            chans = (_safe(lambda tid=tid: _graph(ctx.actor_id, f"/teams/{tid}/channels?$select=id,displayName,webUrl"),
                           skipped, "Channels") or {}).get("value", [])
            for c in chans[: int(args.get("max_channels", 5))]:
                cid = ms_oauth.graph_id(c["id"], "channel id")
                res = _safe(lambda tid=tid, cid=cid: _graph(ctx.actor_id, f"/teams/{tid}/channels/{cid}/messages?$top=20"),
                            skipped, "Channel messages")
                for m in (res or {}).get("value", []):
                    tm = _ts(m.get("lastModifiedDateTime") or m.get("createdDateTime"))
                    if tm and tm >= since and _mentions_me(m, me["id"]):
                        add_mention(f"{t.get('displayName')} › {c.get('displayName')}", m, c.get("webUrl") or "")
    else:
        skipped.append("Channel mentions: " + _skip_msg("channel_messages"))

    mentions.sort(key=lambda m: m["when"] or "", reverse=True)
    append_audit(ctx.principal.audit_id, "aios", "read:teams_activity", "graph:/me/chats+channels", "ALLOW",
                 f"{len(messaged)} chat(s) with new messages, {len(mentions)} mention(s); skipped={len(skipped)}")
    return {"since": since.isoformat(), "messaged_me": messaged[:25], "mentions": mentions[:25], "skipped": skipped,
            "quarantine_note": untrusted.quarantine_note(scanned)}


# ---------------------------------------------------------------- READ: Calendar bookings

def calendar_bookings(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Meetings on your calendar that someone else organised (who booked time with you)."""
    _require_ms(ctx.actor_id)
    if not _has_cap(ctx.actor_id, "calendar"):
        return {"bookings": [], "skipped": [f"Calendar: {_skip_msg('calendar')}"]}
    days = max(1, min(int(args.get("days", 14)), 60))
    start = dt.datetime.now(dt.timezone.utc).replace(microsecond=0) - dt.timedelta(days=int(args.get("past_days", 0)))
    end = start + dt.timedelta(days=days)
    q = urllib.parse.urlencode({
        "startDateTime": start.isoformat().replace("+00:00", "Z"), "endDateTime": end.isoformat().replace("+00:00", "Z"),
        "$select": "subject,start,end,organizer,isOrganizer,attendees,createdDateTime,responseStatus,webLink,isOnlineMeeting,isCancelled",
        "$orderby": "start/dateTime", "$top": "100",
    })
    skipped: list[str] = []
    res = _safe(lambda: _graph(ctx.actor_id, f"/me/calendarView?{q}"), skipped, "Calendar") or {}
    out = []
    for e in res.get("value", []):
        if e.get("isCancelled") or e.get("isOrganizer"):
            continue
        org = ((e.get("organizer") or {}).get("emailAddress") or {})
        out.append({"subject": e.get("subject") or "(no subject)", "organizer": org.get("name") or org.get("address") or "Unknown",
                    "start": (e.get("start") or {}).get("dateTime"), "end": (e.get("end") or {}).get("dateTime"),
                    "booked_at": e.get("createdDateTime"), "response": (e.get("responseStatus") or {}).get("response"),
                    "attendees": len(e.get("attendees") or []), "online": bool(e.get("isOnlineMeeting")),
                    "web_url": e.get("webLink")})
    append_audit(ctx.principal.audit_id, "aios", "read:calendar_bookings", "graph:/me/calendarView", "ALLOW",
                 f"{len(out)} meeting(s) organised by others in the next {days} day(s)")
    return {"window_days": days, "bookings": out, "skipped": skipped,
            "awaiting_reply": [b for b in out if b["response"] in ("none", "notResponded")]}


# ---------------------------------------------------------------- READ: SharePoint brief

_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(])")
_SIGNAL_WORDS = re.compile(r"\b(shall|must|required?|requirement|limit|max(?:imum)?|min(?:imum)?|tolerance|margin|deadline|"
                           r"decision|risk|interface|verify|verification|purpose|objective|scope|overview|approach|process)\b", re.I)
_SIGNAL = re.compile(r"\b(shall|must|required?|requirement|limit|max(imum)?|min(imum)?|tolerance|margin|deadline|"
                     r"decision|risk|interface|verify|verification|revision|release|approved?)\b|\d", re.I)


def _resolve_doc(ctx: Ctx, args: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Drive/item ids from a cite (m365:<drive>:<item>), a SharePoint/OneDrive link, or a search query."""
    m365, ms_oauth = _ms()
    cite = str(args.get("cite") or "")
    if cite.startswith("m365:"):
        _, d, i = cite.split(":", 2)
        return d, i, {}
    url = str(args.get("url") or "")
    if url.startswith("https://"):
        enc = "u!" + base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
        item = _graph(ctx.actor_id, f"/shares/{ms_oauth.graph_id(enc, 'share link')}/driveItem?$select=id,name,parentReference")
        return (item.get("parentReference") or {}).get("driveId", ""), item.get("id", ""), {}
    query = str(args.get("query") or "").strip()
    if not query:
        raise ValueError("Name the document, paste its link, or pick it from SharePoint.")
    hits = [h for h in m365.search_files(ctx.actor_id, query, 8) if not h["is_folder"] and h.get("cite")]
    if not hits:
        raise Skipped(f"No SharePoint or OneDrive file you can open matches '{query}'.")
    return hits[0]["drive_id"], hits[0]["id"], {"alternatives": [{"name": h["name"], "cite": h["cite"]} for h in hits[1:5]]}


_BACKMATTER = re.compile(r"\b(references?|bibliography|works cited|index|acronyms?|abbreviations|glossary|appendix|"
                         r"table of contents|contents|acknowledg\w+|revision history|change log)\b", re.I)
_CITATIONY = re.compile(r"https?://|www\.|\bISBN\b|\bpp?\.\s*\d|\bet al\b|\bVol\.|\bNo\.\s*\d|\b(?:NPR|ISO|IEEE|ANSI|STD|SP)[- ]?\d|"
                        r"\.{4,}|\b\d{4}\)", re.I)


def _sentence_score(s: str, pi: int, n_passages: int, section: str) -> float:
    """Prefer substantive statements early in the document; skip reference lists, tables of contents and indexes."""
    if _BACKMATTER.search(section) or len(_CITATIONY.findall(s)) >= 2:
        return 0.0
    words = s.split()
    digits = sum(ch.isdigit() for ch in s) / max(1, len(s))
    caps = sum(w[:1].isupper() for w in words) / max(1, len(words))
    if digits > 0.12 or caps > 0.6 or len(words) < 8:
        return 0.0
    signal = len(_SIGNAL_WORDS.findall(s)) + (0.5 if re.search(r"\d", s) else 0)
    statement = 1.0 if re.search(r"\b(is|are|was|were|provides?|describes?|defines?|ensures?|requires?|includes?|must|shall|will)\b",
                                 s, re.I) else 0.0
    position = 2.0 * (1 - pi / max(1, n_passages))          # earlier is usually the overview
    return signal + statement + position


def sharepoint_brief(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """A short, extractive brief of one document with document / revision / section citations."""
    _require_ms(ctx.actor_id)
    m365, _ = _ms()
    if not _has_cap(ctx.actor_id, "files"):
        raise Skipped(_skip_msg("files"))
    drive, item, extra = _resolve_doc(ctx, args)
    meta = index.sharepoint_meta(ctx.actor_id, drive, item)
    # Access is SharePoint's decision: the metadata read above already ran under your delegated token.
    passages = m365.item_text(ctx.actor_id, drive, item)
    cite = f"m365:{drive}:{item}"
    scanned = untrusted.scan("\n".join(p["text"] for p in passages), f"sharepoint:{meta['name']}")
    focus = [t for t in re.findall(r"[a-z0-9][a-z0-9\-]{2,}", str(args.get("focus") or "").lower())]

    sentences: list[tuple[float, int, dict[str, str], str]] = []
    for pi, p in enumerate(passages):
        for s in _SENT.split(re.sub(r"\s+", " ", p["text"]).strip()):
            if not 40 <= len(s) <= 400:
                continue
            score = _sentence_score(s, pi, len(passages), str(p.get("section", ""))) + 3 * sum(t in s.lower() for t in focus)
            if score > 0:
                sentences.append((score, pi, p, s))
    top = sorted(sentences, key=lambda x: (-x[0], x[1]))[: int(args.get("points", 5))]
    top.sort(key=lambda x: x[1])
    cits = [Citation(n=i + 1, cite=cite, title=meta["name"], revision=meta["revision"], section=p.get("section", ""),
                     quote=s, url=meta["web_url"], release_status=meta["release_status"], data_class=meta["data_class"])
            for i, (_, _, p, s) in enumerate(top)]
    answer_lines = [f"- {c.quote} [{c.n}]" for c in cits]
    v = citations.validate("\n".join(answer_lines), cits, {cite: passages}, require_released=False)
    ids = ontology.extract_ids("\n".join(p["text"] for p in passages))
    doc_acl = acl_mod.sharepoint_acl(ctx.actor_id, drive, item, ctx.principal.oid, ctx.principal.tenant_id)
    ontology.reconcile_spec_document(drive, item, meta["name"], meta["revision"], meta["release_status"], meta["data_class"],
                                     meta["web_url"], "\n".join(p["text"] for p in passages), acl=doc_acl["principals"])
    route = model_router.route(meta["data_class"])
    append_audit(ctx.principal.audit_id, "aios", "read:sharepoint_brief", cite, "ALLOW",
                 f"rev {meta['revision']} {meta['release_status']}; {len(v.valid)} citation(s) validated; route {route.provider}")
    return {"document": {**meta, "cite": cite}, "sections": [p.get("section", "") for p in passages][:30],
            "points": [{"n": c.n, "text": c.quote, "section": c.section} for c in v.valid], "citations": v.valid,
            "dropped_citations": v.dropped, "referenced_ids": ids, "route": route.badge,
            "quarantine_note": untrusted.quarantine_note([scanned]), **extra}


# ---------------------------------------------------------------- READ: answer from released sources only

def released_answer(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Answer only from released, permitted, indexed chunks (hybrid RAG). No valid citation -> refusal."""
    from backend.aios.rag import answer as rag_answer

    r = rag_answer.answer(ctx.actor_id, ctx.principal, str(args.get("question") or ""), sources=args.get("sources"))
    return {"ok": r["ok"], "answer": r["answer"], "citations": r["citations"][:6], "dropped": r["dropped"],
            "route": model_router.route(model_router.strictest([c.data_class for c in r["citations"]] or ["general"])).badge,
            "context_tokens": r["context_tokens"], "candidates": r["hits"]}


# ---------------------------------------------------------------- GitHub reads

def _gh():
    from backend.connectors import github_actions, github_client

    return github_client, github_actions


def _cross_check(ctx: Ctx, text: str) -> dict[str, Any]:
    """Requirement + spec cross-check for any GitHub text: WayPoint record, released specs, ontology links."""
    from backend.connectors import waypoint_client

    ids = ontology.extract_ids(text)
    reqs, specs, denied = [], [], []
    for rid in ids["requirements"][:6]:
        rec = None
        from backend.connectors import waypoint_session

        as_user = waypoint_session.connected(ctx.actor_id)
        try:
            rec = (waypoint_client.find_requirement_as_user(ctx.actor_id, rid) if as_user
                   else waypoint_client.get_requirement(rid, ctx.actor_id))
        except PermissionError:
            denied.append(rid)
            continue
        except Exception:
            rec = None
        rec_acl = (list(ctx.principal.ids) if as_user else
                   acl_mod.waypoint_project_acl(str((rec or {}).get("waypoint_project_id") or ""))) if rec else []
        if rec and not visible(rec_acl, ctx.principal.ids):
            denied.append(rid)  # not a member of that WayPoint project (or membership not verifiable)
            continue
        if rec:
            ontology.reconcile_requirement(rec, str(rec.get("waypoint_project_id") or ""), rec.get("access_group", "general"), acl=rec_acl)
        reqs.append({"req_id": rid, "found": bool(rec), "title": (rec or {}).get("title", ""),
                     "shall": str((rec or {}).get("shall_statement") or "")[:400],
                     "status": (rec or {}).get("compliance_status") or (rec or {}).get("verification_status") or ""})
        for h in index.search(rid, ctx.principal.ids, k=3, sources=["sharepoint"], verify=index.live_verifier(ctx.actor_id)):
            specs.append(Citation(n=0, cite=h["source_ref"], title=h["title"], revision=h["revision"], section=h["section"],
                                  quote=h["text"][:240], url=h["url"], release_status=h["release_status"], data_class=h["data_class"]))
    for i, c in enumerate(specs, 1):
        c.n = i
    links = []
    for rid in ids["requirements"][:6]:
        for t, objs in ontology.impact_summary(f"req:{rid}", ctx.principal.ids).items():
            links += [{"via": rid, "type": t, "ref": o["external_ref"], "title": o["title"], "status": o["status"]} for o in objs[:5]]
    return {"ids": ids, "requirements": reqs, "specs": specs, "thread": links, "denied": denied}


def github_list_repos(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Repositories the connected GitHub token can access, optionally filtered by name / owner / visibility."""
    from backend.connectors import github_client as gh

    try:
        res = gh.list_repos()
    except gh.GitHubNotConfigured as e:
        raise Skipped(f"GitHub isn't connected: {e}. Add a GitHub token under Connect tools.")
    except gh.GitHubError as e:
        why = {401: "GitHub rejected the token (HTTP 401): it is expired, revoked or wrong",
               403: "GitHub refused the request (HTTP 403): the token lacks repository access or hit a rate limit",
               0: "GitHub could not be reached"}.get(e.status, f"GitHub returned an error ({e})")
        raise Skipped(why + ".")
    repos = res["repos"]
    name = str(args.get("name") or args.get("query") or "").lower().strip()
    owner = str(args.get("owner") or "").lower().strip()
    vis = str(args.get("visibility") or "").lower()
    if name:
        repos = [r for r in repos if name in r["full_name"].lower() or name in r["description"].lower()]
    if owner:
        repos = [r for r in repos if r["owner"].lower() == owner]
    if vis in ("private", "public"):
        repos = [r for r in repos if r["private"] == (vis == "private")]
    if not args.get("include_archived", True):
        repos = [r for r in repos if not r["archived"]]
    append_audit(ctx.principal.audit_id, "aios", "read:github_repos", "github:repos", "ALLOW", f"{len(repos)} repo(s)")
    return {"repos": repos[: int(args.get("limit") or 50)], "total": len(repos), "all_total": res["total"],
            "filter": {k: v for k, v in {"name": name, "owner": owner, "visibility": vis}.items() if v},
            "errors": res["errors"]}


def github_list_prs(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    gh, _ = _gh()
    res = gh.list_pulls(str(args.get("state") or "open"), 30)
    for pr in res.get("items", []):
        r = ontology.reconcile_pull_request(pr)
        pr["linked_ids"] = r["ids"]["requirements"] + r["ids"]["change_requests"]
        pr.pop("body", None)
    append_audit(ctx.principal.audit_id, "aios", "read:github_prs", "github:pulls", "ALLOW", f"{len(res.get('items', []))} PR(s)")
    return res


def github_list_issues(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Open issues of the configured repository, or (recent / mine) issues updated lately across every repository your
    GitHub account is involved with, read live so a just-raised or just-edited issue is never missed."""
    gh, _ = _gh()
    recent = bool(args.get("days") or args.get("mine") or args.get("recent"))
    if recent:
        days = int(args.get("days") or 7)
        res = gh.account_issues(days, str(args.get("state") or "all"), "created" if args.get("mine") else "all")
        if res.get("error"):
            raise Skipped(_gh_diag(res["error"]))
        me = _gh_login()
        for it in res.get("items", []):
            it["yours"] = bool(me and it.get("author") == me)
        if args.get("mine") and me:
            res["items"] = [i for i in res["items"] if i["yours"]]
        res["label"] = (f"GitHub issues you opened, updated in the last {days} day{'s' if days != 1 else ''}" if args.get("mine")
                        else f"GitHub issues updated in the last {days} day{'s' if days != 1 else ''}")
        res["recent"] = True
    else:
        res = gh.list_issues(str(args.get("state") or "open"), 30, fresh=True)
    for it in res.get("items", []):
        r = ontology.reconcile_issue(it)
        it["linked_ids"] = r["ids"]["requirements"] + r["ids"]["change_requests"]
        it["flags"] = untrusted.scan(it.get("body", ""), "github:issue").flags
        it.pop("body", None)
    append_audit(ctx.principal.audit_id, "aios", "read:github_issues", "github:issues", "ALLOW", f"{len(res.get('items', []))} issue(s)")
    return res


def notifications_check(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    from backend.aios import notifications

    feed = notifications.live_feed(ctx.actor_id, refresh=True)
    items = feed["items"]
    src, kind = str(args.get("source") or "").lower(), str(args.get("kind") or "").lower()
    if src:
        items = [i for i in items if i["source"].lower() == src]
    if kind:
        items = [i for i in items if i["kind"] == kind]
    append_audit(ctx.principal.audit_id, "aios", "read:notifications", "notifications", "ALLOW", f"{len(items)} item(s)")
    return {"items": items, "sources": feed.get("sources", []), "filter": {"source": src, "kind": kind}}


def _gh_login() -> str:
    from backend.aios import notifications

    return notifications._github_me()


def _gh_diag(err: str) -> str:
    e = str(err or "")
    if "401" in e or "Bad credentials" in e:
        return "GitHub rejected the token (401). Reconnect GitHub with a valid token."
    if "403" in e:
        return f"GitHub refused the request (403): the token needs read access to Issues. {e[:160]}"
    if "not set" in e or "not configured" in e.lower():
        return "GitHub isn't connected for your account."
    return f"GitHub couldn't be read just now: {e[:200]}"


def github_pr_inspect(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    gh, gha = _gh()
    n = int(args["number"])
    d = gha.pr_detail(n)
    files = gh._get(f"/repos/{{repo}}/pulls/{n}/files", {"per_page": 100}, cache=False)
    patches = [{"filename": f["filename"], "status": f["status"], "additions": f["additions"], "deletions": f["deletions"],
                "patch": (f.get("patch") or "")[:6000]} for f in files]
    body = untrusted.scan(d.get("body", ""), f"github:pr#{n}")
    rec = ontology.reconcile_pull_request(d)
    xc = _cross_check(ctx, f"{d['title']}\n{body.text}\n{d['head_ref']}\n" + "\n".join(p["patch"] for p in patches))
    append_audit(ctx.principal.audit_id, "aios", "read:github_pr_diff", f"github:pr#{n}", "ALLOW",
                 f"{len(patches)} file(s); head {d['head_sha'][:12]}; {len(xc['requirements'])} linked requirement(s)")
    return {"pr": {k: d[k] for k in ("number", "title", "state", "draft", "author", "head_ref", "base_ref", "head_sha",
                                     "html_url", "checks_summary", "mergeable", "reviews")},
            "checks": d["checks"], "files": patches, "body": body.text[:3000], "body_flags": body.flags,
            "cross_check": xc, "impact": rec.get("impact", [])}


_PATH_RE = re.compile(r"(?<![\w/])((?:[\w.-]+/)*[\w.-]+\.(?:py|ts|tsx|js|jsx|json|ya?ml|toml|md|c|cc|cpp|h|hpp|rs|go|java|sql|sh))(?::(\d+))?")


def github_diagnose(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Deterministic diagnosis of an issue, a PR's failing checks, or a failed Actions run."""
    gh, gha = _gh()
    evidence: list[str] = []
    title = ""
    run = None
    if args.get("run_id"):
        run = gha.run_detail(args["run_id"])
        title = f"Run {run['run'].get('name')} #{run['run'].get('run_number')}"
        evidence = [ln for j in run["jobs"] for ln in j["excerpt"]]
    elif args.get("kind") == "pr":
        d = gha.pr_detail(int(args["number"]))
        title = f"PR #{d['number']}: {d['title']}"
        failing = [c for c in d["checks"] if c["conclusion"] in ("failure", "error", "timed_out")]
        if failing and failing[0].get("run_id"):
            run = gha.run_detail(failing[0]["run_id"])
            evidence = [ln for j in run["jobs"] for ln in j["excerpt"]]
        evidence.append(d.get("body", ""))
    else:
        it = gh._issue(gh._get(f"/repos/{{repo}}/issues/{int(args['number'])}", cache=False))
        title = f"Issue #{it['number']}: {it['title']}"
        evidence = [it["title"], it["body"]]
        ontology.reconcile_issue(it)
    scanned = untrusted.scan("\n".join(evidence), "github:evidence")
    files: list[dict[str, Any]] = []
    for path, line in list(dict.fromkeys(_PATH_RE.findall(scanned.text)))[:5]:
        try:
            f = gha.file_at(path)
        except Exception:
            continue
        if not f["exists"]:
            continue
        lines = f["content"].splitlines()
        ln = int(line) if line else 0
        lo, hi = (max(ln - 8, 0), min(ln + 8, len(lines))) if ln else (0, min(30, len(lines)))
        files.append({"path": path, "line": ln or None, "snippet": "\n".join(f"{i + 1:>5}  {lines[i]}" for i in range(lo, hi))})
    xc = _cross_check(ctx, scanned.text)
    append_audit(ctx.principal.audit_id, "aios", "read:github_diagnose", title[:120], "ALLOW",
                 f"{len(files)} file(s) located; {len(xc['requirements'])} requirement(s); flags={','.join(scanned.flags) or 'none'}")
    return {"title": title, "hints": (run or {}).get("hints", []), "failed_steps": [s for j in (run or {}).get("jobs", []) for s in j["failed_steps"]],
            "log_excerpt": scanned.text[:3000] if run else "", "files": files, "cross_check": xc,
            "quarantine_note": untrusted.quarantine_note([scanned]), "fix_proposal": _propose_fix(ctx, title, scanned, files, xc)}


def _propose_fix(ctx: Ctx, title: str, evidence: untrusted.Untrusted, files: list[dict[str, Any]], xc: dict[str, Any]) -> dict[str, Any]:
    """LLM fix proposal behind the model router. Output can only ever become a DRAFT PR, never a write."""
    route = model_router.route(model_router.strictest([s.data_class for s in xc["specs"]] or ["general"]))
    if route.provider != "bedrock":
        return {"available": False, "reason": f"{route.badge}. Paste the change and say 'draft fix PR' to open it as a draft."}
    try:
        import boto3
    except ImportError:
        return {"available": False, "reason": "boto3 is not installed."}
    prompt = (f"{untrusted.PROMPT_PREAMBLE}\nDiagnose and propose a minimal fix for: {title}\n{evidence.for_prompt()}\n"
              + "\n".join(f"<file path=\"{f['path']}\">\n{f['snippet']}\n</file>" for f in files)
              + "\nRequirements that must still hold:\n" + "\n".join(f"{r['req_id']}: {r['shall']}" for r in xc["requirements"])
              + "\nReturn JSON {\"summary\": str, \"edits\": [{\"path\": str, \"find\": str, \"replace\": str}]}.")
    try:
        from backend.core.config import get_config

        cfg = get_config()
        from backend.aios.llm_loop import guard_llm_call

        guard_llm_call()          # COSMO_LLM=off refuses; otherwise counted
        resp = boto3.client("bedrock-runtime", region_name=cfg.aws_region).converse(
            modelId=route.model_id, messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"temperature": 0.0, "maxTokens": 1500})
        out = json.loads(resp["output"]["message"]["content"][0]["text"])
        return {"available": True, "provenance": untrusted.MODEL, "summary": str(out.get("summary", ""))[:1000],
                "edits": [e for e in out.get("edits", []) if isinstance(e, dict)][:5], "route": route.badge}
    except Exception as e:
        return {"available": False, "reason": f"Model call failed: {type(e).__name__}"}


# ---------------------------------------------------------------- WayPoint reads

def waypoint_requirement(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    from backend.connectors import waypoint_client

    from backend.connectors import waypoint_session

    rid = str(args["req_id"]).upper()
    as_user = waypoint_session.connected(ctx.actor_id)
    if as_user:          # the user's own WayPoint account: WayPoint decides what they can read
        try:
            rec = waypoint_client.find_requirement_as_user(ctx.actor_id, rid)
        except waypoint_session.NotSignedIn as e:
            raise Skipped(str(e)) from e
        rec_acl = list(ctx.principal.ids) if rec else []
    else:
        rec = waypoint_client.get_requirement(rid, ctx.actor_id)
        rec_acl = acl_mod.waypoint_project_acl(str((rec or {}).get("waypoint_project_id") or "")) if rec else []
        if rec and not (acl_mod.waypoint_membership() or {}).get("ok"):
            from backend.aios.waypoint_tools import SIGN_IN

            raise Skipped(SIGN_IN)
    if rec and not visible(rec_acl, ctx.principal.ids):
        raise PermissionError(f"WayPoint doesn't list your account as a member of the project that holds {rid} "
                              "(or membership couldn't be verified).")
    if rec:
        ontology.reconcile_requirement(rec, str(rec.get("waypoint_project_id") or ""), rec.get("access_group", "general"), acl=rec_acl)
    specs = index.search(rid, ctx.principal.ids, k=4, sources=["sharepoint"], verify=index.live_verifier(ctx.actor_id))
    append_audit(ctx.principal.audit_id, "aios", "read:waypoint_requirement", f"waypoint:{rid}", "ALLOW", "found" if rec else "not found")
    return {"req_id": rid, "requirement": rec, "impact": ontology.impact_summary(f"req:{rid}", ctx.principal.ids),
            "specs": [{"cite": s["source_ref"], "title": s["title"], "revision": s["revision"], "section": s["section"],
                       "text": s["text"][:300], "url": s["url"]} for s in specs]}


def ontology_impact(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    oid = str(args["obj_id"])
    ids = ctx.principal.ids
    return {"obj": ontology.get(oid, ids), "impact": ontology.impact_summary(oid, ids),
            "graph": ontology.neighbourhood(oid, int(args.get("depth", 2)), ids)}


# ---------------------------------------------------------------- DRAFT (sandboxed)

def _save_draft(ctx: Ctx, tool: str, sandbox: str, payload: dict[str, Any], result: dict[str, Any]) -> str:
    did = f"DRF-{uuid.uuid4().hex[:8].upper()}"
    with LOCK, conn() as c:
        c.execute("insert into aios_drafts values (?,?,?,?,?,?,?)",
                  (did, tool, ctx.actor_id, sandbox, json.dumps(payload, default=str)[:200000], json.dumps(result, default=str), now()))
        c.commit()
    return did


def sandbox_fix_pr(args: dict[str, Any]) -> str | None:
    _, gha = _gh()
    branch = str(args.get("branch") or "")
    if not branch.startswith(gha.FIX_PREFIX):
        return f"Draft fixes must use a {gha.FIX_PREFIX}* branch."
    if not args.get("edits"):
        return "No file changes to stage."
    return None


def github_draft_fix_pr(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Fix branch + DRAFT pull request. Never touches the base branch; cannot be merged from here."""
    from backend.core import actions

    _, gha = _gh()
    ref = args.get("ref_number")
    p = {"base": args.get("base"), "branch": args.get("branch") or f"{gha.FIX_PREFIX}{ref or uuid.uuid4().hex[:6]}",
         "title": args.get("title") or (f"Fix #{ref}" if ref else "Cosmo fix"), "body": args.get("body") or "", "edits": args.get("edits")}
    p["branch"] = gha.safe_branch(p["branch"] if str(p["branch"]).startswith(gha.FIX_PREFIX) else gha.FIX_PREFIX + str(p["branch"]))
    reason = actions._tool_block("github.fix_pr", actions.SPECS["github.fix_pr"])
    if reason:
        raise PermissionError(reason)
    preview = actions._p_fix_pr(ctx.actor_id, p)  # validates paths/sizes, normalises p, computes diff
    if preview.get("blocked"):
        return {"blocked": preview["blocked"]}
    xc = _cross_check(ctx, f"{p['title']}\n{p['body']}\n" + "\n".join(e["content"][:20000] for e in p["edits"]))
    body = [p["body"], "", "---", "**Cosmo digital-thread check** (generated; draft for human review)"]
    if ref:
        body.append(f"Fixes #{int(ref)}")
    for r in xc["requirements"]:
        body.append(f"- {r['req_id']} ({'found in WayPoint' if r['found'] else 'NOT found in WayPoint'}): {r['shall'][:200]}")
    for s in xc["specs"][:5]:
        body.append(f"- Spec: {s.title} rev {s.revision} § {s.section}")
    if not xc["requirements"]:
        body.append("- No requirement id referenced. Add one if this change affects a baselined requirement.")
    res = gha.fix_pr(p["base"], p["branch"], p["title"], "\n".join(body)[:60000], p["edits"], draft=True)
    ontology.reconcile_pull_request({"number": res["number"], "title": p["title"], "state": "open", "body": "\n".join(body),
                                     "head_ref": p["branch"], "base_ref": p["base"], "html_url": res.get("url"), "draft": True})
    did = _save_draft(ctx, "github.draft_fix_pr", f"branch:{p['branch']}", {k: v for k, v in p.items() if k != "edits"}, res)
    return {"draft_id": did, "pr": res, "diff": preview.get("diff", "")[:20000], "cross_check": xc,
            "note": f"Draft PR #{res['number']} opened from {p['branch']}. Merging is a WRITE and needs Inspect Diff → Approve & Commit."}


def sandbox_local(_args: dict[str, Any]) -> str | None:
    return None  # stored only in Cosmo's own draft table: nothing leaves the sandbox


def waypoint_draft_cr(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    rid = str(args.get("req_id") or "").upper()
    if not rid:
        raise ValueError("Name the requirement the change request is for (for example REQ-123).")
    cr_id = f"CR-DRAFT-{uuid.uuid4().hex[:6].upper()}"
    payload = {"cr_id": cr_id, "req_id": rid, "title": str(args.get("title") or f"Change request for {rid}")[:200],
               "reason": str(args.get("reason") or "")[:2000], "proposed": str(args.get("proposed") or "")[:4000], "status": "draft",
               "source": "cosmo"}
    ontology.reconcile_change_request(payload, acl=[f"user:{ctx.principal.oid}"])
    did = _save_draft(ctx, "waypoint.draft_cr", "cosmo:drafts", payload, {"cr_id": cr_id})
    return {"draft_id": did, "change_request": payload, "impact": ontology.impact_summary(f"req:{rid}", ctx.principal.ids),
            "note": "Drafted in Cosmo only. Nothing was sent to WayPoint."}


def teams_prepare_card(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    title = str(args.get("title") or "Summary")[:200]
    lines = [str(x)[:500] for x in (args.get("lines") or [])][:15]
    card = {"type": "AdaptiveCard", "version": "1.5", "body": [{"type": "TextBlock", "weight": "Bolder", "text": title}]
            + [{"type": "TextBlock", "wrap": True, "text": f"• {ln}"} for ln in lines]}
    did = _save_draft(ctx, "teams.prepare_card", "cosmo:drafts", {"title": title}, {"card": card})
    return {"draft_id": did, "card": card, "note": "Prepared only. Posting it to a channel is a WRITE that needs your approval."}


# ---------------------------------------------------------------- WRITE previews / commits (run only via gate)

def _action(name: str):
    from backend.core import actions

    return actions.SPECS[name]


def write_github_merge_preview(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    shown = _action("github.pr_merge").preview(ctx.actor_id, p)
    d = github_pr_inspect(ctx, {"number": p["number"]})
    shown["diff"] = "\n".join(f"--- {f['filename']} ({f['status']} +{f['additions']}/-{f['deletions']})\n{f['patch']}" for f in d["files"])[:60000]
    shown["cross_check"] = {"requirements": d["cross_check"]["requirements"], "denied": d["cross_check"]["denied"]}
    return shown


def write_github_merge_commit(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    from backend.core import actions

    reason = actions._tool_block("github.pr_merge", actions.SPECS["github.pr_merge"])
    if reason:
        raise PermissionError(reason)
    res = _action("github.pr_merge").execute(ctx.actor_id, p)
    ontology.record(ontology.Obj(f"decision:github:merge-{p['number']}", "Decision", "github", f"merge #{p['number']}",
                                 f"Merged PR #{p['number']}", "approved", p.get("sha", "")[:12]))
    ontology.link(f"decision:github:merge-{p['number']}", f"pr:{p['number']}", "decides", source="github")
    return res


def write_teams_post_preview(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    return _action("teams.post_message").preview(ctx.actor_id, p)


def write_teams_post_commit(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    return _action("teams.post_message").execute(ctx.actor_id, p)


def write_sharepoint_publish_preview(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    p["replace"] = True
    return _action("sharepoint.upload_file").preview(ctx.actor_id, p)


def write_sharepoint_publish_commit(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    return _action("sharepoint.upload_file").execute(ctx.actor_id, p)


def _find_cr(cr_id: str) -> dict[str, Any] | None:
    with conn() as c:
        for r in c.execute("select payload_json from aios_drafts where tool = 'waypoint.draft_cr'"):
            d = json.loads(r["payload_json"])
            if d.get("cr_id") == cr_id:
                return d
    from backend.core.dual_memory import load_waypoint_state

    return next((c for c in load_waypoint_state().get("change_requests", []) if c.get("cr_id") == cr_id), None)


def write_waypoint_approve_preview(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    cr_id = str(p.get("cr_id") or "").upper()
    if not cr_id:
        raise ValueError("cr_id is required")
    p["cr_id"] = cr_id
    cr = _find_cr(cr_id)
    if not cr:
        return {"title": f"Approve {cr_id}", "target": cr_id, "summary": [], "blocked": f"{cr_id} was not found."}
    blocked = None
    wp_role = acl_mod.waypoint_user_role(ctx.principal.upn)
    if cr.get("source") == "cosmo":
        blocked = "This CR is a Cosmo draft. Submit it to WayPoint before it can be approved."
    elif not wp_role:
        blocked = "WayPoint has no active user for your account (or membership isn't readable), so it can't record your approval."
    elif wp_role == "viewer":
        blocked = "WayPoint lists your account as a viewer, which is read-only there."
    impact = ontology.impact_summary(f"cr:{cr_id}", ctx.principal.ids)
    diff = cr.get("diff") or {"baseline": "", "proposed": cr.get("proposed", "")}
    return {"title": f"Approve WayPoint change request {cr_id}", "target": cr_id,
            "summary": [["Requirement", str(cr.get("req_id", ""))], ["Status now", str(cr.get("status", ""))],
                        ["Impacted objects", str(sum(len(v) for v in impact.values()))]],
            "diff": json.dumps(diff, indent=2, default=str)[:20000], "impact": impact,
            "warnings": ["Approval changes the requirement baseline for every linked PR and spec."], "blocked": blocked}


def write_waypoint_approve_commit(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    from backend.connectors import waypoint_client
    from backend.core import policy_gate

    policy_gate.enforce_human_approver(ctx.actor_id, "WayPoint CR sign-off", [])
    res = waypoint_client.commit_cr(p["cr_id"], ctx.actor_id, str(p.get("comment") or "Approved in Cosmo after diff inspection"))
    ontology.record(ontology.Obj(f"decision:waypoint:{p['cr_id']}", "Decision", "waypoint", p["cr_id"], f"Approved {p['cr_id']}",
                                 "approved", now()))
    ontology.link(f"decision:waypoint:{p['cr_id']}", f"cr:{p['cr_id']}", "decides", source="waypoint")
    return {**res, "summary": f"approved {p['cr_id']}"}
