from __future__ import annotations

import datetime as dt
import logging
import os
import re
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from backend.connectors import ms_oauth

log = logging.getLogger("cosmo.m365")
from backend.connectors.ms_oauth import GraphError, MicrosoftNotConnected, current_session, graph, graph_id
from backend.core import policy_gate

TEXT_EXT = {".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".xml", ".log", ".ini", ".cfg", ".toml"}
DOC_EXT = {".docx", ".pdf", ".xlsx"}
THREAD_ID_RE = re.compile(r"\b(?:REQ-\d{3,}|CR-\d{3,}|[A-Z]{2,6}-[A-Z]{2,6}-\d{3})\b")
_STOP = {"what", "show", "tell", "about", "the", "and", "for", "with", "from", "this", "that", "are", "is", "any",
         "status", "latest", "current", "recent", "update", "updates", "inside", "find", "me", "my", "our", "of", "in"}
_TEXT_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}


class ScopeMissing(PermissionError):
    pass


def _max_bytes() -> int:
    return int(float(os.environ.get("M365_MAX_DOWNLOAD_MB", "10")) * 1048576)


def _authorize(actor_id: str, resource: str) -> policy_gate.PolicyDecision:
    return policy_gate.authorize(actor_id, "m365_read", resource, required_group="general")


def _need(actor_id: str, cap: str) -> None:
    session = ms_oauth.current_session(actor_id)
    if not ms_oauth.capabilities(session["scopes"]).get(cap):
        perms = " or ".join(ms_oauth.CAPABILITIES[cap][:2])
        raise ScopeMissing(f"Skipped: the signed-in token has no {perms} permission.")


def _section(fn: Callable[[], Any]) -> dict[str, Any]:
    """Run one data section; turn a missing scope or a Graph 403/404 into a clean skip."""
    try:
        return {"items": fn(), "skipped": None, "error": None}
    except ScopeMissing as exc:
        return {"items": [], "skipped": str(exc), "error": None}
    except GraphError as exc:
        if exc.status in (401, 403):
            return {"items": [], "skipped": f"Skipped: Microsoft denied access ({exc.code or exc.status}).", "error": None}
        return {"items": [], "skipped": None, "error": str(exc)}


def _values(res: Any) -> list[dict[str, Any]]:
    return res.get("value", []) if isinstance(res, dict) else []


# ---------------------------------------------------------------- normalizers (no personal names)

def _item(i: dict[str, Any]) -> dict[str, Any]:
    remote = i.get("remoteItem") or {}
    src = remote or i
    parent = src.get("parentReference") or {}
    return {
        "id": src.get("id") or i.get("id"),
        "drive_id": parent.get("driveId"),
        "name": i.get("name") or remote.get("name"),
        "web_url": i.get("webUrl") or remote.get("webUrl"),
        "size": src.get("size"),
        "modified": src.get("lastModifiedDateTime") or i.get("lastModifiedDateTime")
        or (src.get("fileSystemInfo") or {}).get("lastModifiedDateTime") or (i.get("fileSystemInfo") or {}).get("lastModifiedDateTime"),
        "is_folder": "folder" in src,
        "child_count": (src.get("folder") or {}).get("childCount"),
        "mime_type": (src.get("file") or {}).get("mimeType"),
        "cite": f"m365:{parent.get('driveId')}:{src.get('id') or i.get('id')}" if parent.get("driveId") else None,
        "shared_by": (((remote.get("shared") or {}).get("sharedBy") or (remote.get("shared") or {}).get("owner") or {})
                      .get("user") or {}).get("displayName") or "",
        "shared_at": (remote.get("shared") or {}).get("sharedDateTime") or "",
        "modified_by": ((src.get("lastModifiedBy") or i.get("lastModifiedBy") or {}).get("user") or {}).get("displayName") or "",
        "created_by": ((src.get("createdBy") or i.get("createdBy") or {}).get("user") or {}).get("displayName") or "",
    }


# ---------------------------------------------------------------- reads

def status(actor_id: str) -> dict[str, Any]:
    if not ms_oauth.is_connected(actor_id):
        return {"connected": False, **ms_oauth.status()}
    s = ms_oauth.current_session(actor_id)
    return {
        "connected": True,
        "delegated_only": True,
        "account": s["account_fp"],
        "signed_in_as": s.get("ms_email", ""),
        "role_id": s["role_id"],
        "role_source": s.get("role_source", ""),
        "entra_app_roles": s.get("app_roles", []),
        "scopes": s["scopes"],
        "capabilities": ms_oauth.capabilities(s["scopes"]),
        "write_scopes_on_token": ms_oauth.write_scopes(s["scopes"]),
        "session_expires": int(s["session_expires"]),
    }


def list_sites(actor_id: str, search: str = "") -> list[dict[str, Any]]:
    _authorize(actor_id, "sharepoint:sites")
    _need(actor_id, "sites")
    q = urllib.parse.quote(search.strip() or "*")
    res = graph(actor_id, "GET", f"/sites?search={q}&$top=50&$select=id,displayName,name,webUrl,description,lastModifiedDateTime")
    return [{"id": s.get("id"), "name": s.get("displayName") or s.get("name"), "web_url": s.get("webUrl"),
             "description": s.get("description") or "", "modified": s.get("lastModifiedDateTime")} for s in _values(res)]


def list_drives(actor_id: str, site_id: str) -> list[dict[str, Any]]:
    _authorize(actor_id, "sharepoint:drives")
    _need(actor_id, "sites")
    res = graph(actor_id, "GET", f"/sites/{graph_id(site_id, 'site id')}/drives?$select=id,name,driveType,webUrl,description")
    return [{"id": d.get("id"), "name": d.get("name"), "drive_type": d.get("driveType"), "web_url": d.get("webUrl")}
            for d in _values(res)]


def list_children(actor_id: str, drive_id: str, item_id: str = "") -> list[dict[str, Any]]:
    _authorize(actor_id, "sharepoint:items")
    _need(actor_id, "files")
    d = graph_id(drive_id, "drive id")
    base = f"/drives/{d}/items/{graph_id(item_id, 'item id')}" if item_id else f"/drives/{d}/root"
    res = graph(actor_id, "GET", f"{base}/children?$top=200")
    rows = [_item(i) for i in _values(res)]
    for r in rows:
        r["drive_id"] = r["drive_id"] or drive_id
        r["cite"] = r["cite"] or f"m365:{drive_id}:{r['id']}"
    return sorted(rows, key=lambda r: (not r["is_folder"], (r["name"] or "").lower()))


def recent_files(actor_id: str, top: int = 20) -> list[dict[str, Any]]:
    _authorize(actor_id, "onedrive:recent")
    _need(actor_id, "files")
    return [_item(i) for i in _values(graph(actor_id, "GET", "/me/drive/recent"))][:top]


def search_files(actor_id: str, query: str, size: int = 10) -> list[dict[str, Any]]:
    """Microsoft Search over SharePoint/OneDrive files only (entity type driveItem; chat messages are never searched)."""
    _authorize(actor_id, "sharepoint:search")
    _need(actor_id, "files")
    body = {"requests": [{"entityTypes": ["driveItem"], "query": {"queryString": query.strip() or "*"}, "from": 0, "size": size}]}
    hits: list[dict[str, Any]] = []
    for container in _values(graph(actor_id, "POST", "/search/query", body)):
        for hc in container.get("hitsContainers", []):
            for h in hc.get("hits", []):
                row = _item(h.get("resource", {}))
                row["summary"] = ms_oauth.html_to_text(h.get("summary", ""))
                hits.append(row)
    return hits


def item_metadata(actor_id: str, drive_id: str, item_id: str) -> dict[str, Any]:
    _authorize(actor_id, f"sharepoint:item:{item_id}")
    _need(actor_id, "files")
    raw = graph(actor_id, "GET", f"/drives/{graph_id(drive_id, 'drive id')}/items/{graph_id(item_id, 'item id')}")
    row = _item({k: v for k, v in raw.items() if not k.startswith("@")})
    row["drive_id"] = row["drive_id"] or drive_id
    row["etag"] = raw.get("eTag")
    row["created"] = raw.get("createdDateTime")
    return row


def _docling_ok(payload: bytes) -> bool:
    """Docling (layout, tables, page + box provenance) for PDFs up to COSMO_DOCLING_MAX_PAGES; bigger ones use the fast reader."""
    from backend.aios import docparse

    if not docparse.available():
        return False
    try:
        import io

        from pypdf import PdfReader

        return len(PdfReader(io.BytesIO(payload)).pages) <= int(os.getenv("COSMO_DOCLING_MAX_PAGES", "60") or 60)
    except Exception:
        return False


def _docling_passages(payload: bytes, name: str) -> list[dict[str, Any]]:
    """Local parse (nothing leaves this process). Section labels carry the page so Sources show it."""
    from backend.aios import docparse

    parsed = docparse.parse(payload, name)
    out = []
    for p in parsed.passages:
        where = f"p. {p.page}" + (f" · {p.section}" if p.section and p.kind != "heading" else "")
        out.append({"section": where, "label": p.kind if p.kind in ("table", "formula") else "", "text": p.text,
                    "page": p.page, "bbox": p.bbox})
    return out or [{"section": "", "label": "", "text": ""}]


def item_text(actor_id: str, drive_id: str, item_id: str) -> list[dict[str, str]]:
    """Read a file's text into passages. Supported: text formats, .docx, .pdf, .xlsx."""
    _authorize(actor_id, f"sharepoint:item:{item_id}")
    _need(actor_id, "files")
    key = f"{drive_id}:{item_id}"
    cached = _TEXT_CACHE.get(key)
    if cached and cached[0] > time.time():
        return cached[1]
    meta, payload = ms_oauth.download_item(actor_id, drive_id, item_id, _max_bytes())
    ext = Path(meta.get("name", "")).suffix.lower()
    if ext in TEXT_EXT:
        text = payload.decode("utf-8", errors="replace")
        passages = [{"section": f"Lines {i * 40 + 1}-{i * 40 + len(chunk)}", "label": "", "text": "\n".join(chunk)}
                    for i, chunk in enumerate(_chunks(text.splitlines(), 40))]
    elif ext == ".pdf" and _docling_ok(payload):
        passages = _docling_passages(payload, meta.get("name", "document.pdf"))
    elif ext in DOC_EXT:
        from backend.qa.readers import read_document

        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=ext)
        try:
            tmp.write(payload)
            tmp.close()
            passages, _dropped = read_document(tmp.name)
            raw = _plain_passages(tmp.name, ext)
            # The structured reader keeps numbered sections only; a brief, a slide export or a handbook without
            # numbered headings would come back empty. Fall back to page / paragraph text so it can still be read.
            if sum(len(p["text"]) for p in passages) < 0.5 * sum(len(p["text"]) for p in raw):
                passages = raw
        finally:
            os.unlink(tmp.name)
    else:
        raise ValueError(f"In-app reading supports {', '.join(sorted(TEXT_EXT | DOC_EXT))}; open this file in SharePoint instead.")
    _TEXT_CACHE[key] = (time.time() + 300, passages)
    return passages


def _plain_passages(path: str, ext: str) -> list[dict[str, str]]:
    """Every page (PDF) or ~1,500-character run of paragraphs (Word) as a passage, nothing dropped."""
    out: list[dict[str, str]] = []
    try:
        if ext == ".pdf":
            from pypdf import PdfReader

            max_pages = int(os.environ.get("COSMO_PDF_MAX_PAGES", "80") or 80)
            for i, page in enumerate(list(PdfReader(path).pages)[:max_pages], 1):
                t = (page.extract_text() or "").strip()
                if t:
                    out.append({"section": f"Page {i}", "label": "", "text": t})
        elif ext == ".docx":
            from docx import Document

            buf, start, n = [], 1, 0
            for para in Document(path).paragraphs:
                t = para.text.strip()
                if not t:
                    continue
                n += 1
                buf.append(t)
                if sum(len(b) for b in buf) > 1500:
                    out.append({"section": f"Paragraphs {start}-{n}", "label": "", "text": "\n".join(buf)})
                    buf, start = [], n + 1
            if buf:
                out.append({"section": f"Paragraphs {start}-{n}", "label": "", "text": "\n".join(buf)})
    except Exception:
        return []
    return out


def _chunks(seq: list[str], n: int) -> list[list[str]]:
    return [seq[i:i + n] for i in range(0, len(seq), n)] or [[]]


def item_preview(actor_id: str, drive_id: str, item_id: str) -> dict[str, Any]:
    """Short-lived embeddable preview URL (POST /drives/{id}/items/{id}/preview). No token is involved client-side."""
    _authorize(actor_id, f"sharepoint:item:{item_id}")
    _need(actor_id, "files")
    res = graph(actor_id, "POST", f"/drives/{graph_id(drive_id, 'drive id')}/items/{graph_id(item_id, 'item id')}/preview", {})
    return {"embed_url": res.get("getUrl")} if isinstance(res, dict) and res.get("getUrl") else {}


def list_teams(actor_id: str) -> list[dict[str, Any]]:
    _authorize(actor_id, "teams:joined")
    _need(actor_id, "teams")
    res = graph(actor_id, "GET", "/me/joinedTeams?$select=id,displayName,description")
    return [{"id": t.get("id"), "name": t.get("displayName"), "description": t.get("description") or ""} for t in _values(res)]


def list_channels(actor_id: str, team_id: str) -> list[dict[str, Any]]:
    _authorize(actor_id, f"teams:{team_id}")
    _need(actor_id, "channels")
    res = graph(actor_id, "GET", f"/teams/{graph_id(team_id, 'team id')}/channels?$select=id,displayName,description,webUrl,membershipType")
    return [{"id": c.get("id"), "team_id": team_id, "name": c.get("displayName"), "description": c.get("description") or "",
             "web_url": c.get("webUrl"), "membership": c.get("membershipType"), "cite": f"teams:{team_id}:{c.get('id')}"}
            for c in _values(res)]


def channel_files(actor_id: str, team_id: str, channel_id: str) -> list[dict[str, Any]]:
    _authorize(actor_id, f"teams:{team_id}:files")
    _need(actor_id, "channel_files")
    folder = graph(actor_id, "GET", f"/teams/{graph_id(team_id, 'team id')}/channels/{graph_id(channel_id, 'channel id')}/filesFolder")
    drive_id = (folder.get("parentReference") or {}).get("driveId")
    if not drive_id or not folder.get("id"):
        return []
    return list_children(actor_id, drive_id, folder["id"])


def channel_messages(actor_id: str, team_id: str, channel_id: str, top: int = 20) -> list[dict[str, Any]]:
    """Channel posts only (never /chats). Sender names are not returned."""
    _authorize(actor_id, f"teams:{team_id}:messages")
    _need(actor_id, "channel_messages")
    res = graph(actor_id, "GET", f"/teams/{graph_id(team_id, 'team id')}/channels/{graph_id(channel_id, 'channel id')}/messages?$top={int(top)}")
    out = []
    for m in _values(res):
        if m.get("messageType") != "message" or m.get("deletedDateTime"):
            continue
        out.append({
            "id": m.get("id"),
            "created": m.get("createdDateTime"),
            "subject": m.get("subject") or "",
            "text": ms_oauth.html_to_text((m.get("body") or {}).get("content", ""))[:2000],
            "from_app": bool((m.get("from") or {}).get("application")),
            "web_url": m.get("webUrl"),
        })
    return out


def upcoming_events(actor_id: str, days: int = 7, top: int = 15) -> list[dict[str, Any]]:
    _authorize(actor_id, "calendar:me")
    _need(actor_id, "calendar")
    start = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    end = start + dt.timedelta(days=days)
    q = urllib.parse.urlencode({
        "startDateTime": start.isoformat().replace("+00:00", "Z"), "endDateTime": end.isoformat().replace("+00:00", "Z"),
        "$select": "subject,start,end,isOnlineMeeting,webLink,isCancelled", "$orderby": "start/dateTime", "$top": str(top),
    })
    return [{"subject": e.get("subject"), "start": (e.get("start") or {}).get("dateTime"), "end": (e.get("end") or {}).get("dateTime"),
             "online": bool(e.get("isOnlineMeeting")), "web_url": e.get("webLink")}
            for e in _values(graph(actor_id, "GET", f"/me/calendarView?{q}")) if not e.get("isCancelled")]


def my_files(actor_id: str) -> list[dict[str, Any]]:
    """Everything at the top of the person's OneDrive (folders first), so the app shows all files, not only recent ones."""
    _authorize(actor_id, "onedrive:root")
    _need(actor_id, "files")
    rows = [_item(i) for i in _values(graph(actor_id, "GET", "/me/drive/root/children?$top=200"))]
    return sorted(rows, key=lambda r: (not r["is_folder"], (r["name"] or "").lower()))


def shared_with_me(actor_id: str) -> list[dict[str, Any]]:
    _authorize(actor_id, "onedrive:shared")
    _need(actor_id, "files")
    try:
        rows = [_item(i) for i in _values(graph(actor_id, "GET", "/me/drive/sharedWithMe?$top=100"))]
    except GraphError:
        rows = []
    # Microsoft is retiring /me/drive/sharedWithMe: files shared with you also come from your sharing insights
    seen = {r.get("web_url") for r in rows}
    try:
        ins = _values(graph(actor_id, "GET", "/me/insights/shared?$top=50"))
    except GraphError:
        ins = []
    for i in ins:
        ref, vis, last = i.get("resourceReference") or {}, i.get("resourceVisualization") or {}, i.get("lastShared") or {}
        url = ref.get("webUrl") or ""
        who = (last.get("sharedBy") or {})
        if not url or url in seen or (who.get("address") or "").lower() == str(_me_mail(actor_id)).lower():
            continue                                    # files you shared yourself are not "shared with you"
        seen.add(url)
        drive_item = re.search(r"drives/([^/]+)/items/([^/?]+)", ref.get("id") or "")
        rows.append({"id": drive_item.group(2) if drive_item else "", "drive_id": drive_item.group(1) if drive_item else None,
                     "name": vis.get("title") or url.rsplit("/", 1)[-1], "web_url": url, "size": None, "modified": None,
                     "is_folder": False, "child_count": None, "mime_type": vis.get("type") or "",
                     "cite": f"m365:{drive_item.group(1)}:{drive_item.group(2)}" if drive_item else None,
                     "shared_by": who.get("displayName") or "", "shared_at": last.get("sharedDateTime") or "",
                     "modified_by": "", "created_by": ""})
    return rows


def _me_mail(actor_id: str) -> str:
    try:
        return str(current_session(actor_id).get("ms_email") or "")
    except Exception:
        return ""


def past_events(actor_id: str, days: int = 30, top: int = 25) -> list[dict[str, Any]]:
    _authorize(actor_id, "calendar:me")
    _need(actor_id, "calendar")
    end = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    start = end - dt.timedelta(days=days)
    q = urllib.parse.urlencode({
        "startDateTime": start.isoformat().replace("+00:00", "Z"), "endDateTime": end.isoformat().replace("+00:00", "Z"),
        "$select": "subject,start,end,isOnlineMeeting,webLink,isCancelled,organizer", "$orderby": "start/dateTime desc",
        "$top": str(top)})
    return [{"subject": e.get("subject"), "start": (e.get("start") or {}).get("dateTime"), "online": bool(e.get("isOnlineMeeting")),
             "web_url": e.get("webLink"), "organizer": ((e.get("organizer") or {}).get("emailAddress") or {}).get("name")}
            for e in _values(graph(actor_id, "GET", f"/me/calendarView?{q}")) if not e.get("isCancelled")]


def recent_chats(actor_id: str, top: int = 20) -> list[dict[str, Any]]:
    _authorize(actor_id, "teams:chats")
    _need(actor_id, "chats")
    q = urllib.parse.urlencode({"$top": str(min(top, 50)), "$orderby": "lastMessagePreview/createdDateTime desc",
                                "$expand": "lastMessagePreview"})
    res = graph(actor_id, "GET", f"/me/chats?{q}")
    out = []
    for c in _values(res):
        prev = c.get("lastMessagePreview") or {}
        out.append({"title": c.get("topic") or {"oneOnOne": "Direct chat", "group": "Group chat", "meeting": "Meeting chat"}.get(
                        c.get("chatType", ""), "Chat"), "when": prev.get("createdDateTime") or c.get("lastUpdatedDateTime"),
                    "web_url": c.get("webUrl"), "kind": c.get("chatType") or "chat"})
    return out


def activity(actor_id: str, app: str) -> dict[str, Any]:
    """This person's own recent activity inside one app, newest first, each item with its link. Sections the sign-in
    doesn't cover are listed in `skipped` instead of failing."""
    items: list[dict[str, Any]] = []
    skipped: list[str] = []

    def add(fn: Callable[[], list[dict[str, Any]]], label: str) -> None:
        try:
            sec = _section(fn)
        except Exception as e:                        # one section failing never blanks the others
            log.warning("activity section %s failed: %s", label, type(e).__name__)
            sec = {"items": [], "skipped": None, "error": type(e).__name__}
        if sec.get("skipped") or sec.get("error"):
            skipped.append(f"{label}: {sec['skipped'] or 'Microsoft did not answer just now.'}")
        else:
            items.extend(sec.get("items") or [])

    if app == "m365":
        seen: set[str] = set()

        def files(rows: list[dict[str, Any]], kind: str, where: str) -> list[dict[str, Any]]:
            out = []
            for f in rows:
                key = f.get("web_url") or f.get("id") or ""
                if key in seen:
                    continue
                seen.add(key)
                out.append({"kind": "Folder" if f.get("is_folder") else kind, "title": f.get("name"), "when": f.get("modified"),
                            "url": f.get("web_url"), "where": where, "cite": f.get("cite")})
            return out

        add(lambda: files(recent_files(actor_id, 50), "Recent file", "Opened recently"), "Recent files")
        add(lambda: files(my_files(actor_id), "My file", "Your OneDrive"), "OneDrive")
        add(lambda: files(shared_with_me(actor_id), "Shared with me", "Shared with you"), "Shared with you")
        add(lambda: [{"kind": "Site", "title": x.get("name"), "when": x.get("modified"), "url": x.get("web_url"),
                      "where": (x.get("web_url") or "").replace("https://", "")} for x in list_sites(actor_id)], "Sites")
    elif app == "teams":
        add(lambda: [{"kind": "Meeting", "title": e["subject"] or "(no subject)", "when": e["start"], "url": e["web_url"],
                      "where": (f"Organised by {e['organizer']}" if e.get("organizer") else "Calendar")} for e in past_events(actor_id)],
            "Meetings")
        add(lambda: [{"kind": "Upcoming meeting", "title": e["subject"] or "(no subject)", "when": e["start"], "url": e["web_url"],
                      "where": "Calendar"} for e in upcoming_events(actor_id)], "Upcoming meetings")
        add(lambda: [{"kind": "Chat", "title": c["title"], "when": c["when"], "url": c["web_url"], "where": "Teams"}
                     for c in recent_chats(actor_id)], "Chats")
    else:
        raise KeyError(app)
    items.sort(key=lambda r: str(r.get("when") or ""), reverse=True)
    return {"app": app, "items": items, "skipped": skipped}


def overview(actor_id: str) -> dict[str, Any]:
    st = status(actor_id)
    if not st["connected"]:
        return st
    return {
        **st,
        "recent_files": _section(lambda: recent_files(actor_id, 15)),
        "sites": _section(lambda: list_sites(actor_id)),
        "teams": _section(lambda: list_teams(actor_id)),
        "events": _section(lambda: upcoming_events(actor_id)),
    }


# ---------------------------------------------------------------- digital thread + source viewer

def _thread_links(actor_id: str, text: str) -> list[dict[str, Any]]:
    """Link ids found in a Microsoft 365 source to WayPoint change requests and live GitHub PRs/issues."""
    ids = sorted(set(THREAD_ID_RE.findall(text or "")))[:8]
    if not ids:
        return []
    ident = policy_gate.resolve_identity(actor_id)
    links: list[dict[str, Any]] = []
    try:
        from backend.connectors import waypoint

        for cr in waypoint.list_change_requests(ident.groups):
            if cr.get("cr_id") in ids or cr.get("req_id") in ids:
                links.append({"tool": "waypoint", "id": cr["cr_id"], "title": cr.get("title", ""), "status": cr.get("status", ""),
                              "cite": cr["cr_id"], "matched": cr["cr_id"] if cr.get("cr_id") in ids else cr.get("req_id")})
    except Exception:
        pass
    if "engineering" in ident.groups:
        try:
            from backend.connectors import github_client

            for kind, res in (("pull", github_client.list_pulls("all", 50)), ("issue", github_client.list_issues("all", 50))):
                for it in res.get("items", []):
                    hay = f"{it.get('title', '')} {it.get('body', '')}"
                    hit = next((i for i in ids if i in hay), None)
                    if hit:
                        links.append({"tool": "github", "id": f"#{it['number']}", "title": it.get("title", ""), "status": it.get("state", ""),
                                      "url": it.get("html_url"), "kind": kind, "matched": hit})
        except Exception:
            pass
    return [{"tool": "thread", "ids": ids}] + links


def _parse_cite(cite: str) -> tuple[str, str, str]:
    parts = cite.split(":", 2)
    if len(parts) != 3 or not parts[1] or not parts[2]:
        raise ValueError("Malformed Microsoft 365 source reference.")
    return parts[0], parts[1], parts[2]


def inspect(actor_id: str, cite: str, query: str = "") -> dict[str, Any]:
    """Source-viewer payload for a live SharePoint file (m365:drive:item) or Teams channel (teams:team:channel)."""
    kind, a, b = _parse_cite(cite)
    terms = _terms(query)
    if kind == "m365":
        meta = item_metadata(actor_id, a, b)
        text_section = _section(lambda: item_text(actor_id, a, b))
        passages = text_section["items"]
        note = text_section["skipped"] or text_section["error"]
        preview = _section(lambda: item_preview(actor_id, a, b))
        embed = (preview["items"] or {}).get("embed_url") if isinstance(preview["items"], dict) else None
        joined = meta["name"] + "\n" + "\n".join(p["text"] for p in passages)
        links = _thread_links(actor_id, joined)
        thread_ids = next((l["ids"] for l in links if l["tool"] == "thread"), [])
        match = next((p["text"] for p in passages if any(t in p["text"].lower() for t in terms)), "") or \
            next((p["text"] for p in passages if any(i in p["text"] for i in thread_ids)), "")
        return {
            "allowed": True,
            "kind": "m365_file",
            "doc_id": meta["name"],
            "title": meta["name"],
            "revision": "live",
            "status": "Checked" if passages else "Metadata only",
            "release_date": (meta.get("modified") or "")[:10],
            "tool_name": "Microsoft 365 (SharePoint)",
            "access_group": "general",
            "passages": passages[:60] or ([{"section": "Not read in-app", "label": "", "text": note}] if note else []),
            "highlighted_excerpt": match,
            "highlight_terms": sorted(set(terms) | set(thread_ids)),
            "preview": {"allowed": True, "mode": "graph_iframe" if embed else "parsed_excerpt", "doc_id": meta["name"],
                        "embed_url": embed, "sharepoint_web_url": meta.get("web_url")},
            "thread_links": [l for l in links if l["tool"] != "thread"],
            "thread_ids": thread_ids,
            "related_cr": None,
            "source_ref": cite,
        }
    if kind == "teams":
        chans = list_channels(actor_id, a)
        chan = next((c for c in chans if c["id"] == b), None)
        if not chan:
            raise PermissionError("That channel is not visible to your account.")
        msgs = _section(lambda: channel_messages(actor_id, a, b, 30))
        files = _section(lambda: channel_files(actor_id, a, b))
        passages = [{"section": (m["created"] or "")[:16].replace("T", " "), "label": m["subject"], "text": m["text"]}
                    for m in msgs["items"] if m["text"]]
        if msgs["skipped"]:
            passages.insert(0, {"section": "Channel messages", "label": "", "text": msgs["skipped"]})
        file_lines = "\n".join(f"{f['name']}" for f in files["items"][:40]) or (files["skipped"] or "No files in this channel.")
        passages.append({"section": "Channel files", "label": "", "text": file_lines})
        joined = "\n".join(p["text"] for p in passages)
        links = _thread_links(actor_id, joined)
        thread_ids = next((l["ids"] for l in links if l["tool"] == "thread"), [])
        return {
            "allowed": True,
            "kind": "teams_channel",
            "doc_id": chan["name"],
            "title": chan["name"],
            "revision": "live",
            "status": chan.get("membership") or "channel",
            "tool_name": "Microsoft Teams",
            "access_group": "general",
            "passages": passages,
            "highlighted_excerpt": next((p["text"] for p in passages if any(t in p["text"].lower() for t in terms)), ""),
            "highlight_terms": sorted(set(terms) | set(thread_ids)),
            "preview": {"allowed": True, "mode": "parsed_excerpt", "doc_id": chan["name"], "sharepoint_web_url": chan.get("web_url")},
            "channel_files": files["items"][:40],
            "thread_links": [l for l in links if l["tool"] != "thread"],
            "thread_ids": thread_ids,
            "related_cr": None,
            "source_ref": cite,
        }
    raise ValueError("Unknown Microsoft 365 source reference.")


def _terms(question: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9][a-z0-9_.\-]{2,}", (question or "").lower()) if t not in _STOP][:8]


def _card(cite: str, label: str, tool_id: str) -> dict[str, str]:
    return {"cite": cite, "label": label, "kind": "SharePoint" if tool_id == "m365" else "Teams", "tool_id": tool_id,
            "tool_name": "Microsoft 365" if tool_id == "m365" else "Microsoft Teams"}


def check_documents(actor_id: str, question: str, limit: int = 3) -> dict[str, Any]:
    """Deterministic: search, then open the top files and confirm which passages actually contain the terms."""
    terms = _terms(question)
    hits = [h for h in search_files(actor_id, " ".join(terms) or question, 10) if not h["is_folder"] and h.get("cite")]
    checked = []
    for h in hits[:limit]:
        res = _section(lambda h=h: item_text(actor_id, h["drive_id"], h["id"]))
        matches = [p for p in res["items"] if any(t in p["text"].lower() for t in terms)] if terms else res["items"][:1]
        checked.append({**h, "checked": not (res["skipped"] or res["error"]), "matches": len(matches),
                        "excerpt": (matches[0]["text"][:240] if matches else ""), "note": res["skipped"] or res["error"]})
    return {"terms": terms, "hits": hits, "checked": checked}


def live_answer(actor_id: str, question: str, scope: str) -> dict[str, Any]:
    if not ms_oauth.is_connected(actor_id):
        return {"answer": "Microsoft 365 is not connected in this session. Use Sign in with Microsoft to load live SharePoint and Teams data.",
                "sources": [], "source_cards": [], "connected": False}
    lines: list[str] = []
    cards: list[dict[str, str]] = []
    if scope == "m365":
        try:
            res = check_documents(actor_id, question)
        except ScopeMissing as exc:
            return {"answer": f"Microsoft 365 search {str(exc)[0].lower()}{str(exc)[1:]}", "sources": [], "source_cards": [], "connected": True}
        if not res["hits"]:
            lines.append(f"No SharePoint or OneDrive files you can open match '{question.strip()}'.")
        else:
            lines.append(f"Live SharePoint / OneDrive results for '{' '.join(res['terms']) or question.strip()}' "
                         f"({len(res['hits'])} found, top {len(res['checked'])} opened and checked):")
            checked_ids = {c["id"] for c in res["checked"]}
            for c in res["checked"]:
                state = f"{c['matches']} matching passage(s)" if c["checked"] else (c["note"] or "not readable in-app")
                lines.append(f"- {c['name']} ({(c.get('modified') or '')[:10]}) - {state}" + (f": \"{c['excerpt']}\"" if c["excerpt"] else ""))
                cards.append(_card(c["cite"], c["name"], "m365"))
            for h in [h for h in res["hits"] if h["id"] not in checked_ids][:5]:
                lines.append(f"- {h['name']} ({(h.get('modified') or '')[:10]}) - found by search, not opened")
                cards.append(_card(h["cite"], h["name"], "m365"))
    elif scope == "teams":
        terms = _terms(question)
        teams = _section(lambda: list_teams(actor_id))
        if teams["skipped"]:
            lines.append(f"Microsoft Teams: {teams['skipped']}")
        else:
            lines.append(f"Live Microsoft Teams - you are a member of {len(teams['items'])} team(s):")
            for t in teams["items"][:8]:
                chans = _section(lambda t=t: list_channels(actor_id, t["id"]))
                if chans["skipped"] or chans["error"]:
                    lines.append(f"- {t['name']}: {chans['skipped'] or chans['error']}")
                    continue
                lines.append(f"- {t['name']}: " + (", ".join(c["name"] for c in chans["items"][:8]) or "no channels visible"))
                for c in chans["items"][:6]:
                    cards.append(_card(c["cite"], f"{t['name']} > {c['name']}", "teams"))
                    if not terms:
                        continue
                    msgs = _section(lambda c=c: channel_messages(actor_id, t["id"], c["id"], 15))
                    for m in [m for m in msgs["items"] if any(x in m["text"].lower() for x in terms)][:2]:
                        lines.append(f"    · {c['name']} ({(m['created'] or '')[:10]}): \"{m['text'][:200]}\"")
        ev = _section(lambda: upcoming_events(actor_id, 7, 5))
        if ev["items"]:
            lines.append("Upcoming meetings (next 7 days):")
            lines += [f"- {(e.get('start') or '')[:16].replace('T', ' ')} {e['subject']}" for e in ev["items"]]
        elif ev["skipped"]:
            lines.append(f"Calendar: {ev['skipped']}")
    return {"answer": "\n".join(lines), "sources": [c["cite"] for c in cards][:10], "source_cards": cards[:10], "connected": True}


def related_sources(actor_id: str, question: str, limit: int = 3) -> dict[str, Any] | None:
    """For @All answers: add live Microsoft 365 documents to the digital thread when a session is bound."""
    if not ms_oauth.is_connected(actor_id) or len(_terms(question)) == 0:
        return None
    try:
        hits = [h for h in search_files(actor_id, " ".join(_terms(question)), limit + 2) if not h["is_folder"] and h.get("cite")][:limit]
    except (PermissionError, GraphError):
        return None
    if not hits:
        return None
    return {"line": "Related Microsoft 365 documents: " + "; ".join(h["name"] for h in hits),
            "sources": [h["cite"] for h in hits], "source_cards": [_card(h["cite"], h["name"], "m365") for h in hits]}


# ---------------------------------------------------------------- HTTP API surface (shared by server.py and Lambda)

API_GET: dict[str, Callable[[str, dict[str, str]], Any]] = {
    "/api/m365/status": lambda a, q: status(a),
    "/api/m365/me": lambda a, q: status(a),
    "/api/m365/overview": lambda a, q: overview(a),
    "/api/m365/sites": lambda a, q: list_sites(a, q.get("search", "")),
    "/api/m365/drives": lambda a, q: list_drives(a, q["site_id"]),
    "/api/m365/children": lambda a, q: list_children(a, q["drive_id"], q.get("item_id", "")),
    "/api/m365/item": lambda a, q: item_metadata(a, q["drive_id"], q["item_id"]),
    "/api/m365/search": lambda a, q: search_files(a, q.get("q", "")),
    "/api/m365/recent": lambda a, q: recent_files(a),
    "/api/m365/myfiles": lambda a, q: my_files(a),
    "/api/m365/shared": lambda a, q: shared_with_me(a),
    "/api/m365/activity": lambda a, q: activity(a, q.get("app", "m365")),
    "/api/m365/teams": lambda a, q: list_teams(a),
    "/api/m365/channels": lambda a, q: list_channels(a, q["team_id"]),
    "/api/m365/channel/files": lambda a, q: channel_files(a, q["team_id"], q["channel_id"]),
    "/api/m365/channel/messages": lambda a, q: channel_messages(a, q["team_id"], q["channel_id"]),
    "/api/m365/events": lambda a, q: upcoming_events(a),
}


def api_get(actor_id: str, path: str, q: dict[str, str]) -> Any:
    try:
        return API_GET[path](actor_id, q)
    except ScopeMissing as exc:
        return {"skipped": str(exc), "items": []}
    except GraphError as exc:
        if exc.status in (401, 403):
            return {"skipped": f"Skipped: Microsoft denied access ({exc.code or exc.status}).", "items": []}
        raise
