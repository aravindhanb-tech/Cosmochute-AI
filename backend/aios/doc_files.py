"""Find and open one file by its name (e.g. a bare "<name>.pdf" message) across every place the user can read files:

  SharePoint / OneDrive   Microsoft Search under the user's delegated token (needs a Files permission)
  WayPoint                documents in the WayPoint projects the user belongs to (their own WayPoint sign-in)
  Cosmo document library  files already read into Cosmo's index (local or synced), filtered by the user's access

Found -> a short overview with real citations, the section list, and what to ask next.
Not found -> exactly which places were checked and what each one needs (sync, sign-in or a permission).
No file name is special-cased: matching works on whatever name the user typed.
"""

from __future__ import annotations

import json
import re
from typing import Any

from backend.aios import citations, untrusted
from backend.aios.citations import Citation
from backend.aios.workflows import Ctx, Skipped

EXTS = ("pdf", "docx", "xlsx")
FILE_RX = re.compile(r"([^\s\"'“”<>/\\|*?:]+\.(?:" + "|".join(EXTS) + r"))\b", re.I)
_QUOTED = re.compile(r"[\"“']([^\"”']{1,160}\.(?:" + "|".join(EXTS) + r"))[\"”']", re.I)
_REV = re.compile(r"(?:^|[\s_\-.])rev(?:ision)?[\s_\-.]?([a-z0-9]{1,4})(?=$|[\s_\-.])", re.I)
_SECTION = re.compile(r"\b(?:section|sec\.?|§|chapter|part)\s*([\w.]+)", re.I)
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9“\"(])")


def filename_in(q: str) -> str:
    """The file name in a message: a quoted name (may contain spaces), a whole-message name, or the token ending in .pdf."""
    q = (q or "").strip()
    m = _QUOTED.search(q)
    if m:
        return m.group(1).strip()
    if re.fullmatch(r"[^\n]{1,160}\.(?:" + "|".join(EXTS) + r")", q, re.I) and not re.search(
            r"\b(?:open|read|summari[sz]e|brief|show|find|what|who|where|how|is|in|from|about)\b\s", q, re.I):
        return q                                                    # the whole message is the name, spaces included
    m = FILE_RX.search(q)
    return m.group(1) if m else ""


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _stem(name: str) -> str:
    return re.sub(r"\.(?:" + "|".join(EXTS) + r")$", "", name.strip(), flags=re.I)


def _rev_hint(name: str) -> str:
    m = _REV.search(_stem(name))
    return m.group(1).upper() if m else ""


def _score(want: str, *names: str, doc_id: str = "", revision: str = "") -> int:
    """3 exact file name, 2 same name without extension / doc number + revision, 1 doc number only, 0 no match."""
    w, ws = _norm(want), _norm(_stem(want))
    best = 0
    for n in names:
        if not n:
            continue
        if _norm(n) == w:
            return 3
        if _norm(_stem(n)) == ws or (ws and len(ws) >= 5 and ws in _norm(n)):
            best = max(best, 2)
    if doc_id and _norm(doc_id) and _norm(doc_id) in ws:
        rh = _rev_hint(want)
        best = max(best, 2 if (not rh or rh == (revision or "").upper()) else 1)
    return best


def _focus_terms(focus: str) -> list[str]:
    stop = {"the", "and", "what", "does", "say", "about", "this", "that", "pdf", "file", "document", "doc", "section", "tell", "me"}
    return [t for t in re.findall(r"[a-z0-9][a-z0-9\-]{2,}", (focus or "").lower()) if t not in stop]


# ---------------------------------------------------------------- the three places

def _sharepoint(ctx: Ctx, name: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from backend.aios import m365_tools

    where = "SharePoint / OneDrive"
    ms = m365_tools._ms()
    try:
        if not ms.is_connected(ctx.actor_id):
            return [], {"source": where, "status": "not_connected", "note": "Microsoft isn't signed in"}
        if not ms.capabilities(ms.token_scopes(ctx.actor_id)["scopes"]).get("files"):
            return [], {"source": where, "status": "needs_permission",
                        "note": f"needs the Microsoft permission {ms.CAPABILITY_ASK.get('files', 'Files.Read.All')}"}
        from backend.connectors import m365_client

        hits = m365_client.search_files(ctx.actor_id, _stem(name), 10)
    except Exception as e:                                   # never crash the answer: report the source as unreachable
        return [], {"source": where, "status": "error", "note": f"couldn't be searched just now ({type(e).__name__})"}
    out = []
    for h in hits:
        if h.get("is_folder") or not h.get("cite"):
            continue
        s = _score(name, h.get("name") or "")
        if s:
            out.append({"where": where, "score": s, "name": h["name"], "cite": h["cite"], "url": h.get("web_url") or "",
                        "modified": h.get("modified") or ""})
    return out, {"source": where, "status": "searched", "note": f"{len(out)} matching file(s)"}


def _waypoint(ctx: Ctx, name: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from backend.aios import waypoint_docs
    from backend.connectors import waypoint_session

    where = "WayPoint"
    try:
        if not waypoint_session.connected(ctx.actor_id):
            return [], {"source": where, "status": "not_connected", "note": "WayPoint isn't connected"}
        docs = waypoint_docs.documents(ctx.actor_id, force=True)
    except Exception as e:
        return [], {"source": where, "status": "error", "note": f"couldn't be searched just now ({type(e).__name__})"}
    out = []
    for d in docs:
        s = _score(name, d.get("filename") or "", d.get("title") or "", doc_id=d.get("doc_number") or "", revision=d.get("revision") or "")
        if s:
            out.append({"where": where, "score": s, "name": d.get("filename") or d.get("title"), "doc": d,
                        "ref": waypoint_docs.ref_for(d), "project": d.get("project", "")})
    return out, {"source": where, "status": "searched", "note": f"{len(docs)} document(s) in your projects checked"}


def _library_docs(ctx: Ctx) -> list[dict[str, Any]]:
    """One row per indexed document the user may read (ACL applied, then re-checked live)."""
    from backend.aios import identity, index, waypoint_docs
    from backend.aios.db import conn

    ids = set(ctx.principal.ids)
    try:
        ids |= waypoint_docs.visible_ids(ctx.actor_id)
    except Exception:
        pass
    verify = index.live_verifier(ctx.actor_id)
    with conn() as c:
        rows = [dict(r) for r in c.execute(
            "select source, source_ref, doc_id, title, revision, release_status, data_class, acl, acl_source, url, "
            "min(chunk_seq) as seq from aios_chunks group by source_ref")]
    out = []
    for r in rows:
        try:
            if identity.visible(json.loads(r["acl"] or "[]"), ids) and verify(r):
                out.append(r)
        except Exception:
            continue                                           # fail closed on anything unexpected
    return out


def _library(ctx: Ctx, name: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    where = "Cosmo document library"
    try:
        docs = _library_docs(ctx)
    except Exception as e:
        return [], {"source": where, "status": "error", "note": f"couldn't be read ({type(e).__name__})"}
    out = []
    for d in docs:
        s = _score(name, d["title"] or "", d["source_ref"] or "", doc_id=d["doc_id"] or "", revision=d["revision"] or "")
        if s:
            out.append({"where": where, "score": s, "name": d["title"],
                        "ref": d["source_ref"], "row": d})
    return out, {"source": where, "status": "searched", "note": f"{len(docs)} readable document(s) checked"}


# ---------------------------------------------------------------- overview of one indexed document

def _chunks(ref: str) -> list[dict[str, Any]]:
    from backend.aios.db import conn

    with conn() as c:
        return [dict(r) for r in c.execute("select section, text, title, revision, release_status, data_class, url, chunk_seq "
                                           "from aios_chunks where source_ref = ? order by chunk_seq", (ref,))]


def _overview(ctx: Ctx, ref: str, focus: str, display_name: str) -> dict[str, Any]:
    from backend.aios import ontology
    from backend.aios.workflows import _sentence_score
    from backend.core.store import append_audit

    rows = _chunks(ref)
    if not rows:
        raise Skipped("That file is listed but hasn't been read into Cosmo yet.")
    head = rows[0]
    sections = list(dict.fromkeys(r["section"] for r in rows if r["section"]))
    want_sec = _SECTION.search(focus or "")
    pick = rows
    if want_sec:
        key = want_sec.group(1).lower().rstrip(".")
        sel = [r for r in rows if (r["section"] or "").lower().startswith(key) or re.search(rf"\b{re.escape(key)}\b", (r["section"] or "").lower())]
        pick = sel or rows
    passages = [{"section": r["section"] or "", "text": r["text"]} for r in pick]
    terms = _focus_terms(focus)
    scored: list[tuple[float, int, dict[str, str], str]] = []
    for pi, p in enumerate(passages):
        for s in _SENT.split(re.sub(r"\s+", " ", p["text"]).strip()):
            if not 30 <= len(s) <= 400:
                continue
            sc = _sentence_score(s, pi, len(passages), p["section"]) + 3 * sum(t in s.lower() for t in terms)
            if want_sec and pick is not rows:
                sc += 1                                     # reading one section: keep its sentences in order
            if sc > 0 or (want_sec and pick is not rows):
                scored.append((sc, pi, p, s))
    n = 6 if want_sec else 5
    top = (sorted(scored, key=lambda x: x[1]) if want_sec and pick is not rows else sorted(scored, key=lambda x: (-x[0], x[1])))[:n]
    top.sort(key=lambda x: x[1])
    title = head["title"] or display_name
    cits = [Citation(n=i + 1, cite=ref, title=title, revision=head["revision"] or "", section=p["section"], quote=s,
                     url=head["url"] or "", release_status=head["release_status"] or "", data_class=head["data_class"] or "general")
            for i, (_, _, p, s) in enumerate(top)]
    v = citations.validate("\n".join(f"- {c.quote} [{c.n}]" for c in cits), cits, {ref: passages}, require_released=False)
    text = "\n".join(r["text"] for r in rows)
    scan = untrusted.scan(text, f"document:{title}")
    append_audit(ctx.principal.audit_id, "aios", "read:open_file", ref, "ALLOW", f"{len(v.valid)} citation(s); focus={bool(focus)}")
    return {"document": {"name": display_name or title, "title": title, "web_url": head["url"] or "", "revision": head["revision"] or "",
                         "release_status": head["release_status"] or "", "cite": ref},
            "sections": sections[:30], "section_asked": want_sec.group(1) if want_sec else "",
            "section_found": bool(want_sec and pick is not rows),
            "points": [{"n": c.n, "text": c.quote, "section": c.section} for c in v.valid], "citations": v.valid,
            "referenced_ids": ontology.extract_ids(text), "quarantine_note": untrusted.quarantine_note([scan])}


# ---------------------------------------------------------------- the tool

def open_file(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Find a file by name in SharePoint/OneDrive, WayPoint and Cosmo's library; open the best match."""
    from backend.aios import waypoint_docs, workflows

    focus = str(args.get("focus") or "").strip()
    cite = str(args.get("cite") or "").strip()
    name = str(args.get("filename") or "").strip()
    if cite:                                                    # a follow-up on the document already open
        if cite.startswith("m365:"):
            r = workflows.sharepoint_brief(ctx, {"cite": cite, "focus": focus, "points": 6 if focus else 5})
            return {"found": True, "filename": name or r["document"]["name"], "where": "SharePoint / OneDrive", "kind": "sharepoint",
                    "checked": [], "focus": focus, "brief": r, "alternatives": []}
        r = _overview(ctx, cite, focus, name)
        return {"found": True, "filename": name or r["document"]["name"], "where": "Cosmo document library", "kind": "library",
                "checked": [], "focus": focus, "brief": r, "alternatives": []}
    if not name:
        raise Skipped("Tell me the file name, for example report.pdf.")
    found, checked = [], []
    for fn in (_sharepoint, _waypoint, _library):
        hits, status = fn(ctx, name)
        found += hits
        checked.append(status)
    found.sort(key=lambda h: (-h["score"], {"Cosmo document library": 0, "WayPoint": 1, "SharePoint / OneDrive": 2}[h["where"]]))
    base = {"filename": name, "checked": checked, "focus": focus}
    if not found:
        return {**base, "found": False, "alternatives": []}
    best = found[0]
    alts = [{"name": h["name"], "where": h["where"]} for h in found[1:6]]
    try:
        if best["where"] == "SharePoint / OneDrive":
            r = workflows.sharepoint_brief(ctx, {"cite": best["cite"], "focus": focus})
            return {**base, "found": True, "where": best["where"], "kind": "sharepoint", "brief": r, "alternatives": alts}
        if best["where"] == "WayPoint":
            waypoint_docs.sync(ctx.actor_id)                    # make sure Cosmo has read it before summarising
            if not _chunks(best["ref"]):
                return {**base, "found": True, "where": "WayPoint", "kind": "unread", "brief": None, "alternatives": alts,
                        "note": f"It's in WayPoint ({best['project']}), but Cosmo couldn't read its text yet. "
                                "It may be a scanned file without a text layer."}
            r = _overview(ctx, best["ref"], focus, best["name"])
            return {**base, "found": True, "where": f"WayPoint · {best['project']}", "kind": "library", "brief": r, "alternatives": alts}
        r = _overview(ctx, best["ref"], focus, name)
        return {**base, "found": True, "where": best["where"], "kind": "library", "brief": r, "alternatives": alts}
    except Skipped as e:
        return {**base, "found": True, "where": best["where"], "kind": "unread", "brief": None, "alternatives": alts, "note": str(e)}
