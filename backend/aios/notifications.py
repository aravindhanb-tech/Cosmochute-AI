"""Proactive live notifications for the signed-in person, from their own connected sources only.

  meeting   Teams/Outlook meetings starting within COSMO_NOTIFY_MEETING_MINUTES (default 30) or in progress,
            with a one-click brief (attendees, agenda, linked files, meeting chat)
  invite    meetings someone else booked with you in the last COSMO_NOTIFY_INVITE_HOURS (default 72), still ahead:
            what, when, who organised it, who is invited, where (Teams / room), the agenda and your response,
            with one click to prepare for it
  document  SharePoint/OneDrive files released or approved recently that aren't indexed at that revision yet;
            finding one starts a background index sync for this person (released files only)
  mention   Teams @mentions of you in the last day
  git       GitHub PRs awaiting your review / assigned to you, failed GitHub Actions runs on your branches (latest per
            workflow and branch), GitLab MRs where you're reviewer or assignee, failed GitLab pipelines on your branches
  issue     GitHub issues raised or updated in the last COSMO_NOTIFY_ISSUE_DAYS (3) across your account's repositories,
            read live (a just-raised issue, including your own, shows on the next check)
  waypoint  documents added to your WayPoint projects in the last 3 days
  webhook   pushed events (GitHub / GitLab / WayPoint webhooks) stored in aios_notifications
Each source is read through the same tool gate as chat (so its permissions and audit apply). There is no sample data:
an app with nothing new gives an empty list, and every app's state (checked / not connected / couldn't be read) is
returned in `sources`. Results are cached per person for COSMO_NOTIFY_CACHE_SECONDS (30); "Check now" bypasses it.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import threading
import time
from typing import Any

from backend.aios.db import LOCK, conn

_SQL = """create table if not exists aios_notifications (
  notif_id text primary key, audience text not null, kind text not null, source text not null, title text not null,
  detail text not null default '', url text not null default '', prompt text not null default '', at text not null,
  created_at real not null)"""
_CACHE: dict[str, tuple[float, list[dict[str, Any]], list[dict[str, Any]]]] = {}
_SYNCING: dict[str, float] = {}


def _nid(*parts: Any) -> str:
    return "n-" + hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _parse(ts: Any) -> dt.datetime | None:
    if not ts:
        return None
    try:
        d = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def push(audience: str, kind: str, source: str, title: str, detail: str = "", url: str = "", prompt: str = "",
         dedupe: str = "") -> str:
    """Store a pushed (webhook) notification. audience: 'all' or a provider identity such as 'gitlab:<username>'."""
    nid = _nid(dedupe or f"{source}|{title}|{detail}")
    with LOCK, conn() as c:
        c.execute(_SQL)
        c.execute("insert or ignore into aios_notifications values (?,?,?,?,?,?,?,?,?,?)",
                  (nid, audience, kind, source, title[:200], detail[:400], url[:500], prompt[:200], _now().isoformat(), time.time()))
        c.commit()
    _CACHE.clear()
    return nid


def _pushed(audiences: set[str], days: int = 3) -> list[dict[str, Any]]:
    with conn() as c:
        c.execute(_SQL)
        rows = c.execute("select * from aios_notifications where created_at > ? order by created_at desc limit 60",
                         (time.time() - days * 86400,)).fetchall()
    return [{"id": r["notif_id"], "kind": r["kind"], "source": r["source"], "title": r["title"], "detail": r["detail"],
             "url": r["url"], "prompt": r["prompt"], "at": r["at"]} for r in rows if r["audience"] in audiences]


# ---------------------------------------------------------------- sources

def _call(actor_id: str, principal: Any, tool: str, args: dict[str, Any]) -> dict[str, Any] | None:
    from backend.aios import gate

    try:
        out = gate.invoke(actor_id, tool, args, principal=principal)
    except Exception:
        return None
    return out.get("result") if out.get("status") == "ok" else None


def meetings(actor_id: str, principal: Any) -> list[dict[str, Any]]:
    lead = int(os.environ.get("COSMO_NOTIFY_MEETING_MINUTES", "30") or 30)
    r = _call(actor_id, principal, "calendar.meetings", {"days_back": 1, "days_ahead": 1, "max_pages": 1})
    out = []
    now = _now()
    for e in (r or {}).get("meetings") or []:
        s, en = _parse(e.get("start")), _parse(e.get("end"))
        if not s or not en or e.get("cancelled") or e.get("your_response") == "declined":
            continue
        live = s <= now < en
        soon = now < s <= now + dt.timedelta(minutes=lead)
        if not (live or soon):
            continue
        mins = max(0, int((s - now).total_seconds() // 60))
        out.append({"id": _nid("meeting", e.get("ref"), e.get("start")), "kind": "meeting", "source": "Calendar",
                    "title": e.get("subject") or "Meeting",
                    "detail": "In progress now" if live else ("Starting now" if mins == 0 else f"Starts in {mins} min"),
                    "url": e.get("join_url") or e.get("web_link") or "", "join_url": e.get("join_url") or "",
                    "meeting": _facts(e),
                    "prompt": f"Prepare me for the meeting \"{e.get('subject') or ''}\" on {_iso(e.get('start'))[:10]}", "at": e.get("start"),
                    "ref": e.get("ref"), "urgent": True})
    return out


def _iso(ts: Any) -> str:
    d = _parse(ts)
    return d.isoformat().replace("+00:00", "Z") if d else ""


def _facts(e: dict[str, Any]) -> dict[str, Any]:
    """The meeting itself, as fields the notification card shows (the browser formats the times in local time)."""
    org = (e.get("organizer") or {}).get("name") or ""
    people = [a.get("name") or a.get("email") or "" for a in e.get("attendees") or []
              if (a.get("email") or "").lower() != ((e.get("organizer") or {}).get("email") or "").lower()]
    where = "Teams meeting" if e.get("teams_meeting") else ("Online meeting" if e.get("online") else "")
    if e.get("location"):
        where = f"{where} · {e['location']}" if where else e["location"]
    agenda = (e.get("agenda") or e.get("body_preview") or "").strip()
    return {"start": _iso(e.get("start")), "end": _iso(e.get("end")), "organizer": org,
            "attendees": [p for p in people if p][:8], "attendee_count": len([p for p in people if p]),
            "where": where, "agenda": agenda[:280] + ("…" if len(agenda) > 280 else ""),
            "your_response": e.get("your_response") or "", "recurrence": e.get("recurrence") or "",
            "booked_at": _iso(e.get("booked_at")), "join_url": e.get("join_url") or "", "web_link": e.get("web_link") or ""}


def invites(actor_id: str, principal: Any) -> list[dict[str, Any]]:
    """Meetings another person booked with you recently that are still ahead of you."""
    hours = int(os.environ.get("COSMO_NOTIFY_INVITE_HOURS", "72") or 72)
    r = _call(actor_id, principal, "calendar.meetings", {"days_back": 0, "days_ahead": 30, "booked_by_others": True, "max_pages": 2})
    now = _now()
    out = []
    for e in (r or {}).get("meetings") or []:
        booked, start = _parse(e.get("booked_at")), _parse(e.get("start"))
        if not booked or not start or start <= now or e.get("cancelled") or e.get("your_response") == "declined":
            continue
        if booked < now - dt.timedelta(hours=hours):
            continue
        f = _facts(e)
        who = f["organizer"] or "Someone"
        others = f["attendee_count"] - 1
        detail = f"{who} invited you" + (f" and {others} other{'s' if others != 1 else ''}" if others > 0 else "")
        if f["where"]:
            detail += f" · {f['where']}"
        out.append({"id": _nid("invite", e.get("event_id") or e.get("ref"), e.get("start")), "kind": "invite", "source": "Calendar",
                    "title": e.get("subject") or "Meeting", "detail": detail,
                    "url": f["join_url"] or f["web_link"], "join_url": f["join_url"], "meeting": f,
                    "prompt": f"Prepare me for the meeting \"{e.get('subject') or ''}\" on {f['start'][:10]}",
                    "at": f["booked_at"] or e.get("start"), "urgent": start <= now + dt.timedelta(hours=24)})
    return out[:8]


def _indexed_revisions() -> dict[str, str]:
    with conn() as c:
        try:
            return {r["source_ref"]: r["revision"] for r in c.execute("select distinct source_ref, revision from aios_chunks")}
        except Exception:
            return {}


def documents(actor_id: str, principal: Any) -> list[dict[str, Any]]:
    from backend.aios import index
    from backend.connectors import m365_client, ms_oauth

    if not ms_oauth.is_connected(actor_id):
        return []
    days = int(os.environ.get("COSMO_NOTIFY_DOC_DAYS", "3") or 3)
    try:
        hits = [h for h in m365_client.search_files(actor_id, "*", 25) if not h["is_folder"] and h.get("cite")]
    except Exception:
        return []
    cutoff = _now() - dt.timedelta(days=days)
    have = _indexed_revisions()
    out, new = [], False
    for h in hits:
        m = _parse(h.get("modified"))
        if not m or m < cutoff:
            continue
        try:
            meta = index.sharepoint_meta(actor_id, h["drive_id"], h["id"])
        except Exception:
            continue
        if meta["release_status"] != "released":
            continue
        indexed = have.get(h["cite"]) == meta["revision"]
        new |= not indexed
        out.append({"id": _nid("doc", h["cite"], meta["revision"]), "kind": "document", "source": "SharePoint",
                    "title": h["name"], "detail": f"Released revision {meta['revision']}" + ("" if indexed else " · indexing for you"),
                    "url": h.get("web_url") or "", "prompt": f"Brief me on {h['name']}", "at": h.get("modified")})
    if new:
        _sync_in_background(actor_id, principal)
    return out[:6]


def _sync_in_background(actor_id: str, principal: Any) -> None:
    key = principal.audit_id
    if _SYNCING.get(key, 0) > time.time() - 600:
        return
    _SYNCING[key] = time.time()

    def run() -> None:
        from backend.aios import index

        try:
            index.sync_sharepoint(actor_id, principal, "*")
        except Exception:
            pass

    threading.Thread(target=run, name="cosmo-doc-sync", daemon=True).start()


def mentions(actor_id: str, principal: Any) -> list[dict[str, Any]]:
    r = _call(actor_id, principal, "teams.mentions", {"days": 1, "max_chats": 15, "max_teams": 5, "max_channels": 8, "limit": 8})
    return [{"id": _nid("mention", m.get("ref")), "kind": "mention", "source": "Teams", "title": f"{m.get('from') or 'Someone'} mentioned you",
             "detail": f"{m.get('where') or ''}: {(m.get('snippet') or '')[:140]}".strip(": "), "url": m.get("web_url") or "",
             "prompt": f"Show my Teams mentions from today", "at": m.get("when")} for m in (r or {}).get("mentions") or []][:6]


def _github_me() -> str:
    from backend.connectors import github_client

    try:
        st, me = github_client._call("GET", "/user")
        return str(me.get("login") or "") if st == 200 and isinstance(me, dict) else ""
    except Exception:
        return ""


def git(actor_id: str, principal: Any) -> list[dict[str, Any]]:
    from backend.connectors import github_client, gitlab_client

    out: list[dict[str, Any]] = []
    if github_client.configured() and (me := _github_me()):
        for p in github_client.list_pulls("open", 30).get("items", []):
            role = "review requested" if me in (p.get("requested_reviewers") or []) else ("assigned to you" if me in (p.get("assignees") or []) else "")
            if role:
                out.append({"id": _nid("gh-pr", p["number"], p.get("head_sha") or p.get("updated_at")), "kind": "git", "source": "GitHub",
                            "title": f"PR #{p['number']} {p['title']}", "detail": role.capitalize(), "url": p.get("html_url") or "",
                            "prompt": f"Show PR #{p['number']} diff", "at": p.get("updated_at")})
        mine = {p.get("head_ref") for p in github_client.list_pulls("open", 30).get("items", []) if p.get("author") == me}
        latest: set[tuple[str, str]] = set()
        for r in github_client.list_workflow_runs(15).get("items", []):     # newest first: the latest run per workflow+branch
            k = (str(r.get("name")), str(r.get("branch")))
            if k in latest:
                continue
            latest.add(k)
            if r.get("conclusion") == "failure" and (r.get("actor") == me or r.get("branch") in mine):
                out.append({"id": _nid("gh-run", r.get("id")), "kind": "git", "source": "GitHub", "title": f"CI failed: {r.get('name') or 'workflow'}",
                            "detail": f"on {r.get('branch')}", "url": r.get("html_url") or "", "prompt": f"Diagnose run {r.get('id')}",
                            "at": r.get("updated_at") or r.get("created_at")})
    if gitlab_client.configured():
        try:
            me = gitlab_client.current_user().get("username") or ""
        except Exception:
            me = ""
        if me:
            mrs = gitlab_client.envelope(gitlab_client.list_merge_requests, "opened", 30).get("items", [])
            for m in mrs:
                role = "review requested" if me in (m.get("requested_reviewers") or []) else ("assigned to you" if me in (m.get("assignees") or []) else "")
                if role:
                    out.append({"id": _nid("gl-mr", m["number"], m.get("head_sha") or m.get("updated_at")), "kind": "git", "source": "GitLab",
                                "title": f"MR !{m['number']} {m['title']}", "detail": role.capitalize(), "url": m.get("html_url") or "",
                                "prompt": f"Show MR !{m['number']}", "at": m.get("updated_at")})
            mine = {m.get("head_ref") for m in mrs if m.get("author") == me}
            for p in gitlab_client.envelope(gitlab_client.list_pipelines, 15).get("items", []):
                if p.get("status") == "failed" and p.get("ref") in mine:
                    out.append({"id": _nid("gl-pipe", p.get("id")), "kind": "git", "source": "GitLab", "title": "Pipeline failed",
                                "detail": f"on {p.get('ref')}", "url": p.get("html_url") or "", "prompt": f"Show pipeline {p.get('id')}",
                                "at": p.get("updated_at")})
    return out


def issues(actor_id: str, principal: Any) -> list[dict[str, Any]]:
    from backend.connectors import github_client

    if not github_client.configured():
        return []
    days = int(os.environ.get("COSMO_NOTIFY_ISSUE_DAYS", "3") or 3)
    res = github_client.account_issues(days)
    if res.get("error"):
        raise RuntimeError(res["error"])
    me = _github_me()
    out = []
    for i in res.get("items", [])[:12]:
        created_now = i.get("created_at") == i.get("updated_at") or (i.get("created_at") or "")[:16] == (i.get("updated_at") or "")[:16]
        who = "You opened it" if me and i.get("author") == me else (f"Opened by {i.get('author')}" if created_now else "Updated")
        state = " · closed" if i.get("state") == "closed" else ""
        out.append({"id": _nid("gh-issue", i.get("html_url"), i.get("updated_at")), "kind": "issue", "source": "GitHub",
                    "title": f"Issue #{i['number']} {i.get('title', '')}", "detail": f"{who} · {i.get('repo') or ''}{state}".strip(" ·"),
                    "url": i.get("html_url") or "", "prompt": "Show my recently raised or updated GitHub issues",
                    "at": i.get("updated_at"), "assigned": bool(me and me in (i.get("assignees") or []))})
    return out


def waypoint(actor_id: str, principal: Any) -> list[dict[str, Any]]:
    from backend.aios import waypoint_docs
    from backend.connectors import waypoint_session

    if not waypoint_session.connected(actor_id):
        return []
    cutoff = _now() - dt.timedelta(days=3)
    out = []
    for d in waypoint_docs.documents(actor_id, force=True):
        at = _parse(d.get("uploaded_at"))
        if at and at >= cutoff:
            out.append({"id": _nid("wpdoc", d.get("id"), d.get("revision")), "kind": "document", "source": "WayPoint",
                        "title": f"{d.get('doc_number')} {d.get('title') or ''}".strip(),
                        "detail": f"New in {d.get('project')} · revision {d.get('revision') or '-'} · {d.get('status') or ''}".strip(" ·"),
                        "url": "", "prompt": f"{d.get('filename') or d.get('doc_number')}", "at": d.get("uploaded_at")})
    return out[:6]


def _connected(actor_id: str) -> dict[str, tuple[bool, str]]:
    """App -> (connected, note) from the person's own credentials; nothing is assumed."""
    out: dict[str, tuple[bool, str]] = {}
    try:
        from backend.connectors import ms_oauth

        ms = ms_oauth.is_connected(actor_id)
    except Exception:
        ms = False
    out["Microsoft 365"] = (ms, "" if ms else "Microsoft isn't signed in")
    try:
        from backend.connectors import github_client

        gh = github_client.configured()
    except Exception:
        gh = False
    out["GitHub"] = (gh, "" if gh else "GitHub isn't connected")
    try:
        from backend.connectors import gitlab_client

        gl = gitlab_client.configured()
    except Exception:
        gl = False
    out["GitLab"] = (gl, "" if gl else "GitLab isn't connected")
    try:
        from backend.connectors import waypoint_session

        wp = waypoint_session.connected(actor_id)
    except Exception:
        wp = False
    out["WayPoint"] = (wp, "" if wp else "WayPoint isn't connected")
    return out


def _identities() -> set[str]:
    ids = {"all"}
    try:
        from backend.connectors import github_client, gitlab_client

        if github_client.configured() and (me := _github_me()):
            ids.add(f"github:{me}")
        if gitlab_client.configured():
            ids.add(f"gitlab:{gitlab_client.current_user().get('username')}")
    except Exception:
        pass
    return ids


SOURCES = {"meetings": meetings, "invites": invites, "documents": documents, "mentions": mentions, "git": git, "issues": issues, "waypoint": waypoint}
_APP = {"meetings": ("Calendar", "Microsoft 365"), "invites": ("Meeting invites", "Microsoft 365"), "documents": ("SharePoint", "Microsoft 365"), "mentions": ("Teams", "Microsoft 365"),
        "git": ("GitHub / GitLab", "GitHub"), "issues": ("GitHub issues", "GitHub"), "waypoint": ("WayPoint", "WayPoint")}


def live_feed(actor_id: str, refresh: bool = False) -> dict[str, Any]:
    from backend.aios import identity

    principal = identity.resolve_principal(actor_id)
    ttl = int(os.environ.get("COSMO_NOTIFY_CACHE_SECONDS", "30") or 30)
    hit = _CACHE.get(principal.audit_id)
    if hit and not refresh and hit[0] > time.time():
        return {"items": hit[1], "skipped": [x["name"] for x in hit[2] if x["status"] == "error"], "sources": hit[2], "cached": True}
    items: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    conn_state = _connected(actor_id)
    for name, fn in SOURCES.items():
        label, app = _APP[name]
        ok, note = conn_state.get(app, (True, ""))
        if name == "git" and not ok and conn_state.get("GitLab", (False, ""))[0]:
            ok, note = True, ""
        try:
            got = fn(actor_id, principal)
            items += got
            if not ok and not got:
                sources.append({"name": name, "label": label, "status": "not_connected", "count": 0, "note": note})
            else:
                sources.append({"name": name, "label": label, "status": "checked", "count": len(got), "note": ""})
        except Exception as e:
            sources.append({"name": name, "label": label, "status": "error", "count": 0,
                            "note": f"couldn't be read just now ({str(e)[:120] or type(e).__name__})"})
    skipped = [x["name"] for x in sources if x["status"] == "error"]
    items += _pushed(_identities())
    # a just-booked meeting that is also about to start shows once, as the more urgent "starts in N min" card
    soon = {_iso(it.get("at")) + "|" + it["title"] for it in items if it.get("kind") == "meeting"}
    items = [it for it in items if not (it.get("kind") == "invite" and (it.get("meeting") or {}).get("start", "") + "|" + it["title"] in soon)]
    seen, uniq = set(), []
    for it in items:
        if it["id"] not in seen:
            seen.add(it["id"])
            uniq.append(it)
    uniq.sort(key=lambda x: (not x.get("urgent"), -(_parse(x.get("at")) or dt.datetime.min.replace(tzinfo=dt.timezone.utc)).timestamp()))
    _CACHE[principal.audit_id] = (time.time() + ttl, uniq[:40], sources)
    return {"items": uniq[:40], "skipped": skipped, "sources": sources, "cached": False}


# ---------------------------------------------------------------- webhooks

def from_gitlab_webhook(headers: Any, raw: bytes) -> dict[str, Any]:
    from backend.connectors import gitlab_client

    if not gitlab_client.verify_webhook(headers):
        raise PermissionError("GitLab webhook signature (X-Gitlab-Token) is missing or wrong.")
    ev = gitlab_client.webhook_event(json.loads(raw.decode("utf-8") or "{}"))
    if not ev:
        return {"ok": True, "ignored": True}
    gitlab_client.invalidate()
    for who in ev.get("audience") or ["all"]:
        push(f"gitlab:{who}" if who != "all" else "all", "git", "GitLab", ev["title"], ev.get("detail", ""), ev.get("url", ""),
             ev.get("prompt", ""), dedupe=f"{ev.get('dedupe') or ev['title']}|{who}")
    return {"ok": True, "event": ev.get("kind")}


def poller() -> None:
    """Optional background warm-up (COSMO_NOTIFY_POLL_SECONDS > 0): keeps feeds fresh for people who are signed in."""
    every = int(os.environ.get("COSMO_NOTIFY_POLL_SECONDS", "0") or 0)
    if every <= 0:
        return

    def loop() -> None:
        from backend.connectors import ms_oauth

        while True:
            time.sleep(every)
            for actor in list(getattr(ms_oauth, "connected_actors", lambda: [])()):
                try:
                    live_feed(actor, refresh=True)
                except Exception:
                    pass

    threading.Thread(target=loop, name="cosmo-notify-poll", daemon=True).start()
