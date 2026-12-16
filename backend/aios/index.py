"""Sync-and-Index path: released SharePoint and WayPoint documents into hybrid keyword + vector search.

Every chunk carries source, revision, release_status, data_class and an access list mirrored from the
source tool (Entra user / group ids from SharePoint permissions, WayPoint project members). Retrieval
filters on release status and on the caller's Entra principal ids in SQL *before* any ranking, then
re-checks each SharePoint hit live under the caller's delegated token. Anything that cannot be
verified is dropped (fail-closed). data_class is used only for model routing.

Locally: SQLite FTS5 (BM25) + a 256-dim hashed bag-of-words vector.
AWS: the same rows in Aurora PostgreSQL; `vec` becomes a pgvector column filled by Bedrock embeddings.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import PurePosixPath
from typing import Any, Callable, Iterable

from backend.aios import acl as acl_mod, ontology
from backend.aios.db import LOCK, conn
from backend.core.config import load_env
from backend.core.store import append_audit, now

DIM = 256
_TOKEN = re.compile(r"[a-z0-9][a-z0-9_.\-]{1,}")


# ---------------------------------------------------------------- classification

def _env_list(key: str, default: str) -> list[str]:
    load_env()
    return [x.strip().lower() for x in os.environ.get(key, default).split(",") if x.strip()]


def classify_sharepoint(name: str, path: str, fields: dict[str, Any]) -> tuple[str, str]:
    """(release_status, data_class) from list-item metadata first, then folder/name conventions.
    Unknown release status is NOT treated as released (fail-closed)."""
    f = {str(k).lower(): v for k, v in (fields or {}).items()}
    status = str(f.get("releasestatus") or f.get("release_status") or f.get("status") or f.get("approvalstatus") or "").lower()
    moderation = f.get("_moderationstatus")
    released = status in ("released", "approved", "final", "baselined", "issued") or moderation in (0, "0")
    draftish = status in ("draft", "in review", "pending", "wip", "rejected") or moderation in (1, 2, 3, "1", "2", "3")
    folders = {p.lower() for p in PurePosixPath(path or "").parts}
    if not draftish and folders & set(_env_list("COSMO_RELEASE_FOLDERS", "Released")):
        released = True
    release = "released" if released and not draftish else ("draft" if draftish else "unknown")
    hay = f"{path}/{name} {f.get('dataclass', '')} {f.get('classification', '')} {f.get('sensitivity', '')}".lower()
    data_class = str(f.get("dataclass") or f.get("data_class") or "").lower()
    if not data_class:
        markers = _env_list("COSMO_RESTRICTED_MARKERS", "Restricted,ITAR,EAR,Export")
        data_class = "restricted" if any(m in hay for m in markers) else "general"
    if any(m in hay for m in ("itar", "ear", "export")):
        data_class = "export_controlled"
    return release, data_class


# ---------------------------------------------------------------- embedding (local stand-in for Bedrock Titan)

def embed(text: str) -> list[float]:
    v = [0.0] * DIM
    for tok in _TOKEN.findall((text or "").lower()):
        h = int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=4).digest(), "big")
        v[h % DIM] += 1.0 if (h >> 31) & 1 else -1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [round(x / n, 5) for x in v]


def _cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


# ---------------------------------------------------------------- write side

def upsert_document(*, source: str, source_ref: str, doc_id: str, title: str, revision: str, release_status: str,
                    data_class: str, passages: list[dict[str, str]], acl: list[str], acl_source: str,
                    url: str = "") -> dict[str, Any]:
    """Replace all chunks of one document revision. `acl` comes from the source tool; [] = nobody."""
    principals = sorted(set(acl or []))
    ts = now()
    rows = []
    for i, p in enumerate(passages):
        text = (p.get("text") or "").strip()
        if not text:
            continue
        h = hashlib.sha256(f"{source_ref}|{revision}|{i}|{text}".encode()).hexdigest()
        rows.append((f"{h[:24]}", source, source_ref, doc_id, title, revision, release_status, data_class,
                     json.dumps(principals), acl_source, str(p.get("section") or p.get("label") or f"Part {i + 1}")[:120], text[:4000],
                     url, json.dumps(embed(f"{title} {p.get('section', '')} {text}")), h, ts))
    with LOCK, conn() as c:
        old = [r["chunk_id"] for r in c.execute("select chunk_id from aios_chunks where source_ref = ?", (source_ref,))]
        if old:
            c.executemany("delete from aios_chunks_fts where chunk_id = ?", [(o,) for o in old])
            c.execute("delete from aios_chunks where source_ref = ?", (source_ref,))
        c.executemany("""insert or replace into aios_chunks (chunk_id, source, source_ref, doc_id, title, revision, release_status,
                         data_class, acl, acl_source, section, text, url, vec, content_hash, indexed_at)
                         values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
        c.executemany("insert into aios_chunks_fts (chunk_id, title, section, text) values (?,?,?,?)",
                      [(r[0], r[4], r[10], r[11]) for r in rows])
        c.commit()
    return {"source_ref": source_ref, "chunks": len(rows), "release_status": release_status, "data_class": data_class,
            "acl_principals": len(principals), "acl_source": acl_source}


def sync_sharepoint(actor_id: str, principal: Any, query: str = "*", limit: int = 25) -> dict[str, Any]:
    """Index SharePoint files the signed-in user can open (delegated). Missing scopes are skipped."""
    from backend.connectors import m365_client, ms_oauth

    if not ms_oauth.is_connected(actor_id):
        return {"skipped": "Microsoft is not connected in this session.", "indexed": []}
    try:
        hits = [h for h in m365_client.search_files(actor_id, query, limit) if not h["is_folder"] and h.get("cite")]
    except m365_client.ScopeMissing as e:
        return {"skipped": str(e), "indexed": []}
    done, skipped = [], []
    for h in hits:
        try:
            meta = sharepoint_meta(actor_id, h["drive_id"], h["id"])
            if meta["release_status"] != "released":
                skipped.append({"name": h["name"], "reason": f"not released ({meta['release_status']})"})
                continue
            acl = acl_mod.sharepoint_acl(actor_id, h["drive_id"], h["id"], principal.oid, principal.tenant_id)
            passages = m365_client.item_text(actor_id, h["drive_id"], h["id"])
            res = upsert_document(source="sharepoint", source_ref=h["cite"], doc_id=h["name"], title=h["name"],
                                  revision=meta["revision"], release_status="released", data_class=meta["data_class"],
                                  passages=passages, acl=acl["principals"], acl_source=acl["source"], url=h.get("web_url") or "")
            res["acl_unverified_grants"] = acl["unverified"]
            ontology.reconcile_spec_document(h["drive_id"], h["id"], h["name"], meta["revision"], "released",
                                             meta["data_class"], h.get("web_url") or "", "\n".join(p["text"] for p in passages),
                                             acl=acl["principals"])
            done.append(res)
        except Exception as e:  # one unreadable file never stops the sync
            skipped.append({"name": h.get("name"), "reason": f"{type(e).__name__}: {str(e)[:120]}"})
    append_audit(principal.audit_id, "index", "sync_sharepoint", f"query:{query[:60]}", "ALLOW",
                 f"indexed {len(done)} released doc(s), skipped {len(skipped)}")
    return {"indexed": done, "skipped_files": skipped}


def sharepoint_meta(actor_id: str, drive_id: str, item_id: str) -> dict[str, Any]:
    """Revision, release status and data class of a SharePoint file, from its list item fields."""
    from backend.connectors import ms_oauth
    from backend.connectors.ms_oauth import graph, graph_id

    d, i = graph_id(drive_id, "drive id"), graph_id(item_id, "item id")
    raw = graph(actor_id, "GET", f"/drives/{d}/items/{i}?$expand=listItem($expand=fields)")
    fields = ((raw.get("listItem") or {}).get("fields") or {})
    path = ((raw.get("parentReference") or {}).get("path") or "").split("root:", 1)[-1]
    release, data_class = classify_sharepoint(raw.get("name", ""), path, fields)
    revision = str(fields.get("_UIVersionString") or "")
    if not revision:
        try:
            vers = graph(actor_id, "GET", f"/drives/{d}/items/{i}/versions?$top=1&$select=id,lastModifiedDateTime")
            revision = str(((vers.get("value") or [{}])[0]).get("id") or "")
        except ms_oauth.GraphError:
            revision = ""
    return {"name": raw.get("name", ""), "revision": revision or (raw.get("eTag") or "")[:16] or "current",
            "release_status": release, "data_class": data_class, "path": path, "web_url": raw.get("webUrl") or "",
            "modified": raw.get("lastModifiedDateTime") or ""}


def sync_waypoint(actor_id: str, principal: Any) -> dict[str, Any]:
    """Index WayPoint requirements (the system of record: the current record is the released revision)."""
    from backend.connectors import waypoint_client
    from backend.core.config import get_config

    cfg = get_config()
    if not cfg.waypoint_api_live:
        return {"skipped": "WayPoint API is not configured.", "indexed": []}
    done = []
    members = acl_mod.waypoint_membership()
    if not members["ok"]:
        return {"skipped": "WayPoint project membership isn't readable by the service account, so requirements "
                           "can't be given a verified access list. Nothing was indexed (fail-closed).", "indexed": []}
    for alias, pid in waypoint_client._project_map().items():
        project_acl = acl_mod.waypoint_project_acl(pid)
        status, res = waypoint_client._api("GET", f"/projects/{pid}/requirements")
        if status != 200 or not isinstance(res, list):
            continue
        data_class = "restricted" if waypoint_client._project_group(pid) == "restricted" else "general"  # model routing only
        for req in waypoint_client._flatten(res):
            rid = str(req.get("req_id") or "")
            if not rid:
                continue
            body = "\n".join(str(req.get(k) or "") for k in ("title", "shall_statement", "rationale") if req.get(k))
            rev = str(req.get("updated_at") or "")[:19] or "current"
            upsert_document(source="waypoint", source_ref=f"waypoint:{pid}:{rid}", doc_id=rid, title=f"{rid} {req.get('title', '')}",
                            revision=rev, release_status="released", data_class=data_class,
                            passages=[{"section": "Shall statement", "text": body}], acl=project_acl,
                            acl_source="waypoint_members", url="")
            ontology.reconcile_requirement(req, pid, data_class, acl=project_acl)
            done.append(rid)
    append_audit(principal.audit_id, "index", "sync_waypoint", "waypoint:requirements", "ALLOW", f"indexed {len(done)} requirement(s)")
    return {"indexed": done}


# ---------------------------------------------------------------- read side

def search(query: str, principal_ids: Iterable[str], k: int = 8, sources: Iterable[str] | None = None,
           include_unreleased: bool = False, verify: Callable[[dict[str, Any]], bool] | None = None) -> list[dict[str, Any]]:
    """Hybrid search. The source-ACL + release filter runs in SQL before scoring (pre-retrieval); then
    `verify` re-checks each hit live (e.g. a delegated Graph read). A failed check drops the hit."""
    ids = sorted(set(principal_ids))
    if not ids or not (query or "").strip():
        return []
    where = ["exists (select 1 from json_each(c.acl) j where j.value in (%s))" % ",".join("?" * len(ids))]
    args: list[Any] = list(ids)
    if not include_unreleased:
        where.append("c.release_status = 'released'")
    if sources:
        s = list(sources)
        where.append("c.source in (%s)" % ",".join("?" * len(s)))
        args += s
    terms = [t for t in _TOKEN.findall(query.lower()) if len(t) > 2][:12]
    fts = " OR ".join(f'"{t}"' for t in terms)
    with conn() as c:
        cand: dict[str, dict[str, Any]] = {}
        if fts:
            for r in c.execute(f"""select c.*, bm25(aios_chunks_fts) as bm from aios_chunks_fts f
                                   join aios_chunks c on c.chunk_id = f.chunk_id
                                   where aios_chunks_fts match ? and {' and '.join(where)}
                                   order by bm limit 50""", [fts, *args]):
                cand[r["chunk_id"]] = {**dict(r), "kw": -float(r["bm"])}
        for r in c.execute(f"select c.* from aios_chunks c where {' and '.join(where)} limit 2000", args):
            cand.setdefault(r["chunk_id"], {**dict(r), "kw": 0.0})
    qv = embed(query)
    max_kw = max([x["kw"] for x in cand.values()] + [1e-9])
    scored = []
    for ch in cand.values():
        vs = _cos(qv, json.loads(ch["vec"] or "[]") or [0.0] * DIM)
        score = 0.6 * (ch["kw"] / max_kw if max_kw > 0 else 0) + 0.4 * max(vs, 0)
        if score <= 0.05:
            continue
        ch.pop("vec", None)
        ch["acl"] = json.loads(ch["acl"])
        scored.append({**ch, "score": round(score, 4)})
    ranked = sorted(scored, key=lambda x: -x["score"])
    if verify is None:
        return ranked[:k]
    out, checked = [], {}
    for h in ranked:
        ok = checked.setdefault(h["source_ref"], bool(verify(h)))
        if ok:
            out.append(h)
        if len(out) >= k:
            break
    return out


def live_verifier(actor_id: str) -> Callable[[dict[str, Any]], bool]:
    """Re-check under the caller's own credentials: SharePoint via delegated Graph; WayPoint chunks
    already carry the live membership list; anything else is refused."""
    def _v(hit: dict[str, Any]) -> bool:
        if hit["source"] == "sharepoint":
            return acl_mod.can_read_sharepoint_live(actor_id, hit["source_ref"])
        return hit["source"] == "waypoint" and hit.get("acl_source") == "waypoint_members"
    return _v


def stats() -> dict[str, Any]:
    with conn() as c:
        rows = c.execute("""select source, release_status, data_class, acl_source, count(*) n, count(distinct source_ref) docs
                            from aios_chunks group by 1,2,3,4""").fetchall()
    return {"buckets": [dict(r) for r in rows]}
