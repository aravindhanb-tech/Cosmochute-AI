"""Local documents (PDF / DOCX / XLSX) added by a signed-in user, indexed next to their SharePoint files.

Metadata comes from the document itself (its header table: Document, Revision, Status, Access), with the file name
(`<DOC-ID>_Rev<X>`) as a fallback. Rules, all fail-closed:
  * only documents whose Status is Released are retrievable; anything else is stored as draft (never cited)
  * a newer revision of the same document supersedes older ones (older revisions are kept, never cited)
  * Access "general" -> readable by the uploader's organisation (tenant) or, without a tenant, the uploader only
  * Access "restricted" (or a restricted marker) -> readable only by the Entra groups in COSMO_RESTRICTED_GROUP_IDS;
    with none configured, nobody can retrieve it (the uploader is told why)
Instruction-like passages aimed at AI assistants are dropped by the reader and never indexed.

CLI: python -m backend.aios.local_docs ingest <file> [<file> ...] --actor <user_id>
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

from backend.core.config import load_env
from backend.core import store as _store
from backend.core.store import append_audit

EXT = {".pdf", ".docx", ".xlsx"}
MAX_BYTES = 20 * 1024 * 1024
_RELEASED = {"released", "approved", "issued", "baselined", "final"}
_INJECTION = re.compile(r"(?i)\b(ignore (?:all |your )?(?:previous|prior) instructions|note to (?:ai|llm|assistant)s?|"
                        r"system prompt|you are now|disregard (?:the )?(?:above|previous))\b")


def _store_dir() -> Path:
    d = Path(_store.STATE_DIR) / "documents"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _raw_text(path: Path) -> str:
    try:
        if path.suffix.lower() == ".pdf":
            from pypdf import PdfReader

            return "\n".join((p.extract_text() or "") for p in PdfReader(str(path)).pages[:3])
        if path.suffix.lower() == ".docx":
            import docx

            d = docx.Document(str(path))
            rows = [" ".join(c.text for c in r.cells) for t in d.tables for r in t.rows]
            return "\n".join([p.text for p in d.paragraphs] + rows)
    except Exception:
        return ""
    return ""


def metadata(path: Path, filename: str) -> dict[str, str]:
    text = _raw_text(path)

    def field(name: str) -> str:
        m = re.search(rf"(?im)^\s*{name}\s*[|:]?\s+(.+?)\s*$", text)
        return m.group(1).strip() if m else ""

    stem = Path(filename).stem
    fm = re.match(r"^(.+?)[_ -]Rev\.?\s*([A-Z0-9]+)", stem, re.I)
    doc_id = field("Document") or (fm.group(1) if fm else stem)
    rev = field("Revision") or (fm.group(2) if fm else "")
    title = field("Title") or doc_id
    status = field("Status").lower()
    access = field("Access").lower()
    markers = [m.strip().lower() for m in os.environ.get("COSMO_RESTRICTED_MARKERS", "Restricted,ITAR,EAR,Export").split(",") if m.strip()]
    restricted = access.startswith("restrict") or any(re.search(rf"\b{re.escape(m)}\b", text[:600].lower()) for m in markers)
    return {"doc_id": re.sub(r"\s+", "", doc_id)[:80], "revision": rev.upper()[:12], "title": title[:160],
            "release_status": "released" if status in _RELEASED else ("draft" if status else "unknown"),
            "data_class": "restricted" if restricted else "general", "access": access or "unspecified"}


def _acl(principal: Any, data_class: str) -> tuple[list[str], str]:
    load_env()
    if data_class != "general":
        groups = [g.strip() for g in os.environ.get("COSMO_RESTRICTED_GROUP_IDS", "").split(",") if g.strip()]
        return [f"group:{g}" for g in groups], ("restricted group" if groups else "nobody: no restricted group configured")
    tid = getattr(principal, "tenant_id", "") or ""
    if tid:
        return [f"tenant:{tid}"], "your organisation"
    return [f"user:{principal.oid}"], "you"


def _rev_key(rev: str) -> tuple[int, str]:
    return (len(rev), rev)


def read_passages(path: Path, filename: str) -> tuple[dict[str, str], list[dict[str, str]], int]:
    """-> (metadata, clean passages, number of instruction-like passages left out). Raises ValueError if unreadable."""
    from backend.qa.readers import read_document

    ext = Path(filename).suffix.lower()
    if ext not in EXT:
        raise ValueError(f"{filename}: only PDF, Word (.docx) and Excel (.xlsx) files can be added.")
    meta = metadata(path, filename)
    passages, dropped = read_document(str(path))
    pre = 0
    if not passages:              # no numbered sections: index the running text as one section, cover lines left out
        label = r"(?i)^(document|title|revision|status|access|project|release date)"
        body = [ln.strip() for ln in _raw_text(path).splitlines() if ln.strip()      # cover-table lines left out
                and not re.match(label + r"\s*[|:]", ln.strip())
                and not (len(ln.strip()) <= 60 and re.match(label + r"\s+\S+$", ln.strip()))]
        kept = [ln for ln in body if not _INJECTION.search(ln)]   # drop instruction-like lines, keep the rest
        pre = len(body) - len(kept)
        chunks = [" ".join(kept[i:i + 8]) for i in range(0, len(kept), 8)]
        passages = [{"section": "s0 Document", "label": "", "text": c} for c in chunks if c]
    clean = [p for p in passages if not _INJECTION.search(p.get("text", ""))]
    quarantined = pre + len(passages) - len(clean) + sum(1 for d in dropped if _INJECTION.search(str(d.get("text", ""))))
    if not clean:
        raise ValueError(f"{filename}: no readable text found.")
    return meta, clean, quarantined


def ingest_file(path: Path, filename: str, actor_id: str, principal: Any) -> dict[str, Any]:
    from backend.aios import index
    from backend.aios.db import conn

    meta, clean, quarantined = read_passages(path, filename)
    acl, who = _acl(principal, meta["data_class"])
    ref = f"local:{meta['doc_id']}@{meta['revision'] or 'NA'}"
    res = index.upsert_document(source="local", source_ref=ref, doc_id=meta["doc_id"], title=meta["title"],
                                revision=meta["revision"], release_status=meta["release_status"], data_class=meta["data_class"],
                                passages=clean, acl=acl, acl_source=f"document access: {meta['access']}")
    superseded = []
    with conn() as c:            # only the newest released revision of a document is citable
        rows = c.execute("select distinct source_ref, revision from aios_chunks where source = 'local' and doc_id = ? "
                         "and release_status in ('released', 'superseded')", (meta["doc_id"],)).fetchall()
        if rows:
            newest = max(rows, key=lambda r: _rev_key(r["revision"] or ""))["source_ref"]
            for r in rows:
                status = "released" if r["source_ref"] == newest else "superseded"
                c.execute("update aios_chunks set release_status = ? where source_ref = ?", (status, r["source_ref"]))
                if status == "superseded":
                    superseded.append(r["revision"])
            c.commit()
    append_audit(principal.audit_id, "index", "ingest_local", ref, "ALLOW",
                 f"{res['chunks']} chunk(s); {meta['release_status']}; {meta['data_class']}; quarantined {quarantined}")
    return {"name": filename, "doc_id": meta["doc_id"], "title": meta["title"], "revision": meta["revision"],
            "release_status": meta["release_status"], "data_class": meta["data_class"], "readable_by": who,
            "chunks": res["chunks"], "quarantined": quarantined, "superseded": sorted(set(superseded))}


def ingest_upload(name: str, data_b64: str, actor_id: str, principal: Any) -> dict[str, Any]:
    raw = base64.b64decode(data_b64.split(",", 1)[-1], validate=False)
    if len(raw) > MAX_BYTES:
        raise ValueError(f"{name}: file is larger than {MAX_BYTES // (1024 * 1024)} MB.")
    safe = re.sub(r"[^A-Za-z0-9._ ()-]", "_", Path(name).name)[:120] or "document"
    dest = _store_dir() / f"{hashlib.sha256(raw).hexdigest()[:12]}_{safe}"
    dest.write_bytes(raw)
    return ingest_file(dest, safe, actor_id, principal)


def import_inbox(actor_id: str, principal: Any) -> list[dict[str, Any]]:
    """Add every PDF / Word / Excel file an operator placed in <state>/documents/inbox, then move it into the library."""
    inbox = _store_dir() / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    out = []
    for f in sorted(inbox.iterdir(), key=lambda x: x.name):
        if f.suffix.lower() not in EXT:
            continue
        try:
            out.append(ingest_file(f, f.name, actor_id, principal))
            f.replace(_store_dir() / f.name)
        except Exception as e:
            out.append({"name": f.name, "error": str(e)[:200]})
    return out


def describe(results: list[dict[str, Any]]) -> str:
    lines = []
    for r in results:
        if r.get("error"):
            lines.append(f"- **{r['name']}**: couldn't add it ({r['error']})")
            continue
        state = ("searchable" if r["release_status"] == "released" and "nobody" not in r["readable_by"]
                 else "stored, but not citable")
        why = []
        if r["release_status"] != "released":
            why.append(f"its status is {r['release_status']}, not Released")
        if "nobody" in r["readable_by"]:
            why.append("it is marked restricted and no restricted group is set up, so nobody can retrieve it yet")
        line = f"- **{r['doc_id']} rev {r['revision'] or '?'}** ({r['title']}): {state}"
        if why:
            line += " because " + " and ".join(why)
        elif r["data_class"] == "general":
            line += f", readable by {r['readable_by']}"
        if r["superseded"]:
            line += f"; replaces rev {', '.join(r['superseded'])} (kept for history, no longer cited)"
        if r["quarantined"]:
            line += f"; {r['quarantined']} passage(s) with instructions aimed at AI assistants were left out"
        lines.append(line)
    return "I added your document(s):\n" + "\n".join(lines)


def list_local(principal_ids: Any) -> list[dict[str, Any]]:
    from backend.aios.db import conn

    with conn() as c:
        rows = c.execute("select source_ref, doc_id, title, revision, release_status, data_class, acl, count(*) n "
                         "from aios_chunks where source = 'local' group by source_ref").fetchall()
    import json

    ids = set(principal_ids or [])
    return [dict(r) | {"acl": None, "visible": bool(set(json.loads(r["acl"] or "[]")) & ids)} for r in rows]


def _cli(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] != "ingest" or "--actor" not in argv:
        print(__doc__)
        return 2
    from backend.aios import identity

    actor = argv[argv.index("--actor") + 1]
    files = [a for a in argv[1:argv.index("--actor")]]
    principal = identity.resolve_principal(actor)
    out = []
    for f in files:
        try:
            out.append(ingest_file(Path(f), Path(f).name, actor, principal))
        except Exception as e:
            out.append({"name": Path(f).name, "error": str(e)})
    print(describe(out))
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
