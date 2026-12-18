"""Send a Teams message to people by name, optionally with SharePoint / OneDrive files attached.

WRITE (staged; the user reviews, then approves; nothing is sent before that)
  teams.send_message   POST /chats (1:1 with each person; Graph returns the chat you already have)
                       -> POST /chats/{id}/messages, files as Teams file cards (reference attachments)
                       -> POST /drives/{d}/items/{i}/invite, read access for exactly those people, when the token can share

Names are resolved the same way as meeting invites: the company directory when permitted, else the people you share
chats and meetings with; a first name alone works when it points at one person. A name that matches several people,
or nobody, blocks the send and lists who it could be. Files are found by name in SharePoint / OneDrive; a vague name
that fits several files blocks too, so the wrong document is never sent.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from typing import Any

from backend.aios.m365_people import _EMAIL, _me_email, resolve
from backend.aios.m365_tools import Perms, _ms, _ref
from backend.aios.workflows import Ctx

_GUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def _names(v: Any) -> list[str]:
    v = [v] if isinstance(v, str) else list(v or [])
    return [x.strip() for n in v for x in re.split(r"\s*(?:,|\band\b|&)\s*", str(n)) if x.strip()][:10]


def find_file(actor_id: str, name: str) -> tuple[dict[str, Any] | None, list[str]]:
    """A file by (part of) its name -> (the one clear match, other candidates)."""
    from backend.aios import sharepoint_ask as spa

    m365 = _ms_files()
    if name.startswith("m365:"):
        _, drive, item = name.split(":", 2)
        return m365.item_metadata(actor_id, drive, item), []
    words, acr = spa.terms(name)
    hits = spa._search(actor_id, words, acr, name.lower().endswith(".pdf"))
    if not hits:
        return None, []
    scored = sorted(((spa._score(h, words, acr, h.get("rank", 99), False), h) for h in hits), key=lambda x: -x[0])
    best = scored[0]
    named = [h for s, h in scored if spa.name_hits(h, words, acr) >= max(1, len(words + acr) - 1)]
    if len(named) == 1 or (named and named[0] is best[1] and (len(scored) == 1 or best[0] - scored[1][0] >= 2)):
        f = best[1]
        meta = m365.item_metadata(actor_id, f["drive_id"], f["id"]) if f.get("drive_id") and f.get("id") else f
        return {**f, **{k: v for k, v in meta.items() if v}}, []
    return None, [h.get("name") or "" for _, h in scored[:5]]


def _ms_files():
    from backend.connectors import m365_client

    return m365_client


def _message_html(text: str, files: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    body = "<p>" + "<br>".join(html.escape(line) for line in (text or "").splitlines()) + "</p>" if text else ""
    atts = []
    for f in files:
        g = _GUID.search(str(f.get("etag") or ""))
        if g:
            atts.append({"id": g.group(0).lower(), "contentType": "reference", "contentUrl": f["web_url"], "name": f["name"]})
            body += f'<attachment id="{g.group(0).lower()}"></attachment>'
        else:                                       # no file id to make a card from: the link itself
            body += f'<p><a href="{html.escape(f["web_url"], quote=True)}">{html.escape(f["name"])}</a></p>'
    return body, atts


def _who_is(u: dict[str, Any]) -> str:
    """Why a name didn't resolve, in plain words."""
    if re.fullmatch(r"(?:him|her|them|he|she|they)", str(u.get("name") or ""), re.I):
        return f"“{u['name']}” doesn't say who. Tell me their name"
    return f"“{u['name']}” could be " + (", ".join(f"{x['name']} <{x['email']}>" for x in u["candidates"]) or "nobody I can see")


def preview(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    perms = Perms.load(ctx.actor_id)
    ms = _ms()
    names = _names(p.get("to") or p.get("people") or p.get("person"))
    text = str(p.get("text") or "").strip()[:4000]
    file_names = [str(f) for f in (p.get("files") or []) if str(f).strip()][:5]
    title = "Send a Teams message" + (f" to {', '.join(names)}" if names else "")
    base = {"title": title, "target": "Microsoft Teams", "summary": []}
    if not (perms.has("send_chat") and perms.has("create_chat")):
        missing = [ms.CAPABILITY_ASK[c] for c in ("send_chat", "create_chat") if not perms.has(c)]
        return {**base, "blocked": f"Sending Teams messages needs the Microsoft permission {' and '.join(dict.fromkeys(missing))}, "
                                   "which isn't on your sign-in. Nothing was sent."}
    if not names:
        return {**base, "blocked": "Tell me who to send it to."}
    if not text and not file_names:
        return {**base, "blocked": "Tell me what to say, or which file to send."}
    me = _me_email(ctx)
    pinned = [a for a in p.get("resolved") or [] if isinstance(a, dict) and _EMAIL.match(str(a.get("email") or ""))]
    people, unresolved = (pinned, []) if pinned else resolve(perms, names, me)
    if unresolved:
        lines = [_who_is(u)
                 for u in unresolved]
        return {**base, "blocked": "I need one clear person for each name: " + "; ".join(lines)
                                   + ". Ask again with their full name or email address."}
    p["resolved"] = [{"name": x["name"], "email": x["email"]} for x in people]
    files: list[dict[str, Any]] = [f for f in p.get("resolved_files") or [] if isinstance(f, dict) and f.get("web_url")]
    if file_names and not files:
        for fn in file_names:
            f, others = find_file(ctx.actor_id, fn)
            if not f:
                return {**base, "blocked": f"I couldn't tell which file “{fn}” is"
                                           + (": " + "; ".join(o for o in others if o) if others else ": nothing by that name in your SharePoint / OneDrive")
                                           + ". Ask again with the file's full name."}
            files.append({"name": f.get("name"), "web_url": f.get("web_url"), "drive_id": f.get("drive_id"), "id": f.get("id"),
                          "etag": f.get("etag") or ""})
        p["resolved_files"] = files
    can_share = perms.has("share_files")
    warnings = []
    if files and not can_share:
        warnings.append("They get the file link; anyone who can't open it yet will have to request access "
                        f"(giving access needs {ms.CAPABILITY_ASK['share_files']}).")
    warnings.append("Approving sends this from your Teams account, in your 1:1 chat with each person.")
    body, atts = _message_html(text, files)
    plan = {"to": [x["email"] for x in people], "html": body, "attachments": atts,
            "share": [{"drive_id": f["drive_id"], "id": f["id"], "name": f["name"]} for f in files if can_share and f.get("drive_id")]}
    summary = [["To", ", ".join(f"{x['name']} <{x['email']}>" for x in people)]]
    if text:
        summary.append(["Message", text])
    if files:
        summary.append(["Files", ", ".join(f["name"] for f in files)])
        summary.append(["Access", "read access for them, if they don't have it" if can_share else "link only"])
    return {**base, "title": "Send a Teams message to " + ", ".join(x["name"] for x in people), "summary": summary,
            "diff": json.dumps(plan, indent=2), "warnings": warnings, "blocked": None}


def send(actor_id: str, me: str, emails: list[str], body_html: str, attachments: list[dict[str, Any]] | None = None,
         share: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """The approved send itself: shares the files, then one message in your 1:1 chat with each person."""
    ms = _ms()
    for f in share or []:
        ms.graph(actor_id, "POST", f"/drives/{ms.graph_id(f['drive_id'], 'drive id')}/items/{ms.graph_id(f['id'], 'item id')}/invite",
                 body={"recipients": [{"email": e} for e in emails], "requireSignIn": True, "sendInvitation": False,
                       "roles": ["read"]}, write=True)
    out = []
    for e in emails:
        member = lambda who: {"@odata.type": "#microsoft.graph.aadUserConversationMember", "roles": ["owner"],  # noqa: E731
                              "user@odata.bind": f"https://graph.microsoft.com/v1.0/users('{who}')"}
        chat = ms.graph(actor_id, "POST", "/chats", body={"chatType": "oneOnOne", "members": [member(me), member(e)]}, write=True) or {}
        cid = chat.get("id")
        if not cid:
            out.append({"to": e, "sent": False})
            continue
        msg = ms.graph(actor_id, "POST", f"/chats/{ms.graph_id(cid, 'chat id')}/messages",
                       body={"body": {"contentType": "html", "content": body_html}, "attachments": attachments or []}, write=True) or {}
        out.append({"to": e, "sent": bool(msg.get("id")), "web_url": msg.get("webUrl") or chat.get("webUrl") or ""})
    return out


def commit(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    from backend.core import policy_gate
    from backend.core.store import append_audit

    policy_gate.enforce_human_approver(ctx.actor_id, "Teams message", [])
    pv = preview(ctx, p)
    if pv.get("blocked"):
        raise PermissionError(f"Not sent: {pv['blocked']}")
    plan = json.loads(pv["diff"])
    res = send(ctx.actor_id, _me_email(ctx), plan["to"], plan["html"], plan["attachments"], plan["share"])
    append_audit(ctx.principal.audit_id, "teams", "send_message", _ref(hashlib.sha256(plan["html"].encode()).hexdigest()), "ALLOW",
                 f"{len(plan['to'])} recipient(s); {len(plan['attachments'])} file(s)")
    return {"sent": all(r["sent"] for r in res), "results": res, "files": [a["name"] for a in plan["attachments"]]}


# ---------------------------------------------------------------- upload files from chat to OneDrive, then give access

UPLOAD_FOLDER = "Cosmo uploads"
_SIMPLE_MAX = 4 * 1024 * 1024


def _staged_files(p: dict[str, Any]) -> list[tuple[dict[str, Any], Any]]:
    from backend.aios import waypoint_docs as wd

    out = []
    for f in (p.get("uploads") or [])[:10]:
        if isinstance(f, dict):
            path = wd._staged(f)
            if path is not None:
                out.append(({"sha": f["sha"], "name": wd._safe(f.get("name", ""))}, path))
    return out


def upload_preview(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    perms = Perms.load(ctx.actor_id)
    ms = _ms()
    staged = _staged_files(p)
    names = _names(p.get("share_with"))
    base = {"title": "Upload to your OneDrive" + (f" and share with {', '.join(names)}" if names else ""),
            "target": "SharePoint / OneDrive", "summary": []}
    if not perms.has("write_files"):
        return {**base, "blocked": f"Uploading needs the Microsoft permission {ms.CAPABILITY_ASK['write_files']}, which isn't on "
                                   "your sign-in. Nothing was uploaded."}
    if not staged:
        return {**base, "blocked": "Attach the file in this chat (PDF, Word or Excel), then ask again."}
    people: list[dict[str, str]] = []
    if names:
        pinned = [a for a in p.get("resolved") or [] if isinstance(a, dict) and _EMAIL.match(str(a.get("email") or ""))]
        people, unresolved = (pinned, []) if pinned else resolve(perms, names, _me_email(ctx))
        if unresolved:
            lines = [_who_is(u)
                     for u in unresolved]
            return {**base, "blocked": "I need one clear person for each name: " + "; ".join(lines) + "."}
        p["resolved"] = [{"name": x["name"], "email": x["email"]} for x in people]
    text = str(p.get("text") or "").strip()[:4000]
    message = bool(people) and perms.has("send_chat") and perms.has("create_chat")
    can_share = perms.has("share_files")
    warnings = []
    if people and not can_share:
        warnings.append(f"Giving them access needs {ms.CAPABILITY_ASK['share_files']}; the file is uploaded for you only.")
    if people and not message:
        warnings.append("No Teams message: sending one needs ChatMessage.Send and Chat.Create.")
    warnings.append(f"Approving uploads to OneDrive › {UPLOAD_FOLDER}" + (" and gives the people listed read access." if people and can_share else "."))
    plan = {"files": [f["name"] for f, _ in staged], "sha": [f["sha"] for f, _ in staged], "folder": UPLOAD_FOLDER,
            "share_with": [x["email"] for x in people] if can_share else [], "message_to": [x["email"] for x in people] if message else [],
            "text": text}
    summary = [["Files", ", ".join(plan["files"])], ["Where", f"OneDrive › {UPLOAD_FOLDER}"]]
    if people:
        summary.append(["Access for", ", ".join(f"{x['name']} <{x['email']}>" for x in people)])
    if message:
        summary.append(["Teams message", text or "a note with the file attached"])
    return {**base, "title": "Upload " + ", ".join(plan["files"]) + (f" and share with {', '.join(x['name'] for x in people)}" if people else ""),
            "summary": summary, "diff": json.dumps(plan, indent=2), "warnings": warnings, "blocked": None}


def _upload_one(actor_id: str, name: str, data: bytes) -> dict[str, Any]:
    import urllib.parse
    import urllib.request

    ms = _ms()
    path = f"/me/drive/root:/{urllib.parse.quote(UPLOAD_FOLDER)}/{urllib.parse.quote(name)}:"
    if len(data) <= _SIMPLE_MAX:
        return ms.graph(actor_id, "PUT", path + "/content?@microsoft.graph.conflictBehavior=rename", raw=data, write=True) or {}
    sess = ms.graph(actor_id, "POST", path + "/createUploadSession",
                    body={"item": {"@microsoft.graph.conflictBehavior": "rename"}}, write=True) or {}
    url, res, chunk = sess.get("uploadUrl") or "", {}, 5 * 1024 * 1024        # pre-authenticated upload URL: no token sent
    if not url.startswith("https://"):
        raise PermissionError("OneDrive didn't return an upload link.")
    for i in range(0, len(data), chunk):
        part = data[i:i + chunk]
        req = urllib.request.Request(url, data=part, method="PUT", headers={
            "Content-Length": str(len(part)), "Content-Range": f"bytes {i}-{i + len(part) - 1}/{len(data)}"})
        with urllib.request.urlopen(req, timeout=120) as r:
            body = r.read()
            res = json.loads(body) if body else {}
    return res


def upload_commit(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    from backend.core import policy_gate
    from backend.core.store import append_audit

    policy_gate.enforce_human_approver(ctx.actor_id, "OneDrive upload", [])
    pv = upload_preview(ctx, p)
    if pv.get("blocked"):
        raise PermissionError(f"Not uploaded: {pv['blocked']}")
    plan = json.loads(pv["diff"])
    done = []
    for (f, path) in _staged_files(p):
        it = _upload_one(ctx.actor_id, f["name"], path.read_bytes())
        done.append({"name": it.get("name") or f["name"], "web_url": it.get("webUrl") or "", "id": it.get("id") or "",
                     "drive_id": (it.get("parentReference") or {}).get("driveId") or "", "etag": it.get("eTag") or ""})
    shared = [d for d in done if d["id"] and d["drive_id"]] if plan["share_with"] else []
    sent = []
    if plan["message_to"]:
        body, atts = _message_html(plan["text"] or ("Sharing " + ", ".join(d["name"] for d in done) + " with you."), done)
        sent = send(ctx.actor_id, _me_email(ctx), plan["message_to"], body, atts,
                    [{"drive_id": d["drive_id"], "id": d["id"], "name": d["name"]} for d in shared])
    elif shared:
        ms = _ms()
        for d in shared:
            ms.graph(ctx.actor_id, "POST", f"/drives/{ms.graph_id(d['drive_id'], 'drive id')}/items/{ms.graph_id(d['id'], 'item id')}/invite",
                     body={"recipients": [{"email": e} for e in plan["share_with"]], "requireSignIn": True,
                           "sendInvitation": True, "roles": ["read"]}, write=True)
    append_audit(ctx.principal.audit_id, "sharepoint", "upload_share", ",".join(d["name"] for d in done)[:200], "ALLOW",
                 f"{len(done)} file(s); shared with {len(plan['share_with'])}; messaged {len(plan['message_to'])}")
    return {"uploaded": done, "shared_with": plan["share_with"], "messages": sent}
