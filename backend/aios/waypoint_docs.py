"""Documents live in WayPoint. Cosmo only stages a file the user added in chat, asks them to approve the upload,
sends it to WayPoint as that user, and reads WayPoint's documents to answer questions.

  * Uploading is a WRITE action: the file is held in a staging folder until the user reviews and approves it; it is
    never stored in Cosmo's own library or sent anywhere else.
  * The WayPoint project comes from the user's message, or else from the document text (the one project whose
    name it mentions); if that is unclear the card asks the user to name the project.
  * Status and access come from the document's own header (Released -> released, Restricted -> restricted).
    WayPoint enforces who may upload and who may see restricted documents.
  * Answers: WayPoint documents the user can open are indexed (same reader as before: instruction-like passages are
    dropped) with ACL "wpdoc:<id>". Every question re-reads the user's WayPoint document list (cached for a minute),
    so a document they lose access to stops being retrievable right away.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from backend.core import store as _store
from backend.core.store import append_audit

log = logging.getLogger("cosmo.wpdocs")
EXT = {".pdf", ".docx", ".xlsx"}
MAX_BYTES = 20 * 1024 * 1024
_TTL = 60.0
_LOCK = threading.Lock()
_DOCS: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_GENERIC = {"project", "projects", "the", "and", "of", "for", "system", "systems", "support", "equipment", "science",
            "payload", "lunar", "ground", "rover", "mission", "1", "2", "3"}


class NotConnected(Exception):
    pass


# ---------------------------------------------------------------- staging (before approval)

def _stage_dir() -> Path:
    d = Path(_store.STATE_DIR) / "uploads" / "waypoint_staged"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._ ()-]", "_", Path(name or "document").name)[:120] or "document"


# never uploaded or sent for you, whatever the request: programs and scripts
BLOCKED_EXT = {".exe", ".bat", ".cmd", ".com", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".msi", ".msp",
               ".scr", ".dll", ".sh", ".jar", ".lnk", ".reg", ".hta", ".cpl", ".appx", ".msix"}


def stage(name: str, data_b64: str, any_type: bool = False) -> dict[str, Any]:
    """Keep an attached file until its upload is approved. WayPoint takes PDF / Word / Excel only; an upload to
    your OneDrive or a Teams send (any_type) takes any ordinary file, never a program or script."""
    safe = _safe(name)
    ext = Path(safe).suffix.lower()
    if any_type:
        if ext in BLOCKED_EXT or not ext:
            raise ValueError(f"{safe}: programs, scripts and files without an extension are never uploaded or sent.")
    elif ext not in EXT:
        raise ValueError(f"{safe}: only PDF, Word (.docx) and Excel (.xlsx) files can be added.")
    raw = base64.b64decode(data_b64.split(",", 1)[-1], validate=False)
    if not raw:
        raise ValueError(f"{safe}: the file is empty.")
    if len(raw) > MAX_BYTES:
        raise ValueError(f"{safe}: file is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    sha = hashlib.sha256(raw).hexdigest()
    (_stage_dir() / f"{sha}{Path(safe).suffix.lower()}").write_bytes(raw)
    return {"sha": sha, "name": safe}


def _staged(f: dict[str, Any]) -> Path | None:
    sha = str(f.get("sha") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        return None
    p = _stage_dir() / f"{sha}{Path(_safe(f.get('name', ''))).suffix.lower()}"
    return p if p.exists() and hashlib.sha256(p.read_bytes()).hexdigest() == sha else None


# ---------------------------------------------------------------- WayPoint calls as the user

def _api(actor_id: str, method: str, path: str, **kw: Any) -> tuple[int, Any]:
    from backend.connectors import waypoint_session

    try:
        return waypoint_session.api(actor_id, method, path, **kw)
    except waypoint_session.NotSignedIn as e:
        raise NotConnected(str(e)) from e


def projects(actor_id: str) -> list[dict[str, Any]]:
    status, res = _api(actor_id, "GET", "/projects")
    if status != 200 or not isinstance(res, list):
        raise NotConnected(f"WayPoint didn't return your projects (HTTP {status}).")
    return [{"id": str(p.get("id")), "name": str(p.get("name") or "")} for p in res]


def _words(name: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9][a-z0-9-]*", name.lower()) if w not in _GENERIC and len(w) > 2}


def _pick_project(hint: str, text: str, projs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The project named in the user's message wins; otherwise the single project the document mentions most."""
    h = (hint or "").lower()
    named = [p for p in projs if p["name"].lower() in h or (_words(p["name"]) and _words(p["name"]) & set(re.findall(r"[a-z0-9-]+", h)))]
    if len(named) == 1:
        return named[0]
    if named:
        return None
    t = text.lower()
    scores = [(3 * t.count(p["name"].lower()) + sum(len(re.findall(rf"\b{re.escape(w)}\b", t)) for w in _words(p["name"])), p)
              for p in projs]
    scores = sorted([s for s in scores if s[0] > 0], key=lambda s: -s[0])
    if len(projs) == 1:
        return projs[0]
    if scores and (len(scores) == 1 or scores[0][0] > scores[1][0]):
        return scores[0][1]
    return None


# ---------------------------------------------------------------- the WRITE tool: preview -> (human approval) -> commit

def preview(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    from backend.aios import local_docs
    from backend.connectors import waypoint_session

    files = [f for f in (p.get("files") or []) if isinstance(f, dict)][:10]
    title = "Add " + (f"{len(files)} documents" if len(files) != 1 else "a document") + " to WayPoint"
    if not files:
        return {"title": title, "target": "WayPoint", "summary": [], "blocked": "No file to add."}
    st = waypoint_session.status_for(ctx.actor_id)
    if not st.get("connected"):
        return {"title": title, "target": "WayPoint", "summary": [],
                "blocked": "WayPoint isn't connected for your account. Connect it under Connect tools, then ask again."}
    role = str(st.get("role") or "")
    try:
        projs = projects(ctx.actor_id)
    except NotConnected as e:
        return {"title": title, "target": "WayPoint", "summary": [], "blocked": str(e)}
    by_id = {x["id"]: x for x in projs}
    rows, plan, problems = [], [], []
    for f in files:
        path = _staged(f)
        if not path:
            problems.append(f"{f.get('name', 'a file')} is no longer staged; add it again")
            continue
        meta = local_docs.metadata(path, f["name"])
        proj = by_id.get(str(f.get("project_id") or "")) or _pick_project(str(p.get("project") or ""),
                                                                            f["name"] + "\n" + local_docs._raw_text(path)[:6000], projs)
        if not proj:
            problems.append(f"I couldn't tell which project {meta['doc_id']} belongs to. Say which one: "
                            + ", ".join(x["name"] for x in projs))
            continue
        f["project_id"] = proj["id"]                      # pinned: the approval commits to exactly this project
        status = "released" if meta["release_status"] == "released" else "draft"
        access = "restricted" if meta["data_class"] == "restricted" else "general"
        if access == "restricted" and role not in ("admin", "se_lead"):
            problems.append(f"{meta['doc_id']} is restricted; only WayPoint admins and SE Leads can add restricted documents")
        size = path.stat().st_size
        plan.append({"file": f["name"], "sha256": f["sha"], "project": proj["name"], "doc_number": meta["doc_id"],
                     "revision": meta["revision"], "title": meta["title"], "status": status, "access": access, "bytes": size})
        rows.append([f"{meta['doc_id']} rev {meta['revision'] or '—'}",
                     f"{proj['name']} · {status.title()} · {access.title()} · {max(1, size // 1024)} KB"])
    if role == "viewer":
        problems.append("WayPoint lists your account as a viewer, which can't add documents")
    return {"title": title, "target": ", ".join(sorted({x["project"] for x in plan})) or "WayPoint",
            "summary": rows, "diff": json.dumps(plan, indent=2),
            "warnings": ["The file is stored in WayPoint only, under your WayPoint account. Restricted documents are visible "
                         "to WayPoint admins and SE Leads only."],
            "blocked": "; ".join(problems) or None}


def _multipart(fields: dict[str, str], name: str, data: bytes, ctype: str) -> tuple[bytes, str]:
    b = uuid.uuid4().hex
    out = []
    for k, v in fields.items():
        out.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    out.append(f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\nContent-Type: {ctype}\r\n\r\n'.encode())
    out.append(data + b"\r\n")
    out.append(f"--{b}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={b}"


_CTYPE = {".pdf": "application/pdf",
          ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
          ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


def commit(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    from backend.core import policy_gate

    policy_gate.enforce_human_approver(ctx.actor_id, "WayPoint document upload", [])
    plan = json.loads(preview(ctx, p)["diff"])
    added = []
    for f, item in zip([f for f in p["files"] if _staged(f)], plan):
        path = _staged(f)
        body, ctype = _multipart({"doc_number": item["doc_number"], "revision": item["revision"], "title": item["title"],
                                  "status": item["status"], "access": item["access"]},
                                 f["name"], path.read_bytes(), _CTYPE[path.suffix.lower()])
        status, res = _api(ctx.actor_id, "POST", f"/projects/{f['project_id']}/documents", raw_body=body,
                           content_type=ctype, timeout=60)
        if status not in (200, 201) or not isinstance(res, dict):
            detail = res.get("detail") if isinstance(res, dict) else ""
            raise RuntimeError(f"WayPoint didn't accept {item['doc_number']}: {detail or f'HTTP {status}'}")
        added.append({"doc_number": res["doc_number"], "revision": res["revision"], "status": res["status"],
                      "access": res["access"], "project": item["project"], "superseded": res.get("superseded") or [],
                      "already_there": status == 200})
        path.unlink(missing_ok=True)                      # the file now lives in WayPoint only
        append_audit(ctx.principal.audit_id, "waypoint", "add_document", f"{res['doc_number']}@{res['revision']}", "ALLOW",
                     f"project {item['project']}; {res['status']}; {res['access']}")
    forget(ctx.actor_id)
    try:
        sync(ctx.actor_id, force=True)
    except Exception:
        log.exception("indexing new WayPoint documents failed")
    return {"added": added}


# ---------------------------------------------------------------- reading WayPoint documents for answers

def forget(actor_id: str) -> None:
    with _LOCK:
        _DOCS.pop(actor_id, None)


def documents(actor_id: str, force: bool = False) -> list[dict[str, Any]]:
    """Every document the user can open in WayPoint right now (cached for a minute)."""
    with _LOCK:
        hit = _DOCS.get(actor_id)
    if hit and not force and time.time() - hit[0] < _TTL:
        return hit[1]
    out = []
    for proj in projects(actor_id):
        status, res = _api(actor_id, "GET", f"/projects/{proj['id']}/documents")
        if status == 200 and isinstance(res, list):
            out += [{**d, "project": proj["name"]} for d in res]
    with _LOCK:
        _DOCS[actor_id] = (time.time(), out)
    return out


def visible_ids(actor_id: str) -> set[str]:
    from backend.connectors import waypoint_session

    try:
        if not waypoint_session.connected(actor_id):
            return set()
        return {f"wpdoc:{d['id']}" for d in documents(actor_id)}
    except Exception:
        return set()                                       # fail closed: no WayPoint documents


def ref_for(d: dict[str, Any]) -> str:
    return f"wpdoc:{d['doc_number']}@{d.get('revision') or 'NA'}"


def sync(actor_id: str, force: bool = False) -> int:
    """Index any WayPoint document the user can open that Cosmo hasn't read yet; keep status in step with WayPoint."""
    import tempfile

    from backend.aios import index, local_docs
    from backend.aios.db import conn

    try:
        docs = documents(actor_id, force=force)
    except NotConnected:
        return 0
    added = 0
    for d in docs:
        ref, marker = ref_for(d), f"waypoint_document:{d['sha256']}"
        with conn() as c:
            row = c.execute("select acl_source, release_status, data_class from aios_chunks where source = 'waypoint' "
                            "and source_ref = ? limit 1", (ref,)).fetchone()
            if row and row["acl_source"] == marker:
                if (row["release_status"], row["data_class"]) != (d["status"], d["access"]):
                    c.execute("update aios_chunks set release_status = ?, data_class = ? where source_ref = ?",
                              (d["status"], d["access"], ref))
                    c.commit()
                continue
        status, raw = _api(actor_id, "GET", f"/projects/{d['project_id']}/documents/{d['id']}/content", timeout=60)
        if status != 200 or not isinstance(raw, (bytes, bytearray)) or hashlib.sha256(raw).hexdigest() != d["sha256"]:
            log.warning("could not read WayPoint document %s (HTTP %s)", ref, status)
            continue
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / _safe(d["filename"])
            path.write_bytes(raw)
            try:
                _meta, passages, _q = local_docs.read_passages(path, path.name)
            except ValueError:
                continue
        index.upsert_document(source="waypoint", source_ref=ref, doc_id=d["doc_number"], title=d["title"],
                              revision=d.get("revision") or "", release_status=d["status"], data_class=d["access"],
                              passages=passages, acl=[f"wpdoc:{d['id']}"], acl_source=marker)
        added += 1
    return added
