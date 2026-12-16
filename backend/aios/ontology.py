"""v1 Ontology and Digital Thread.

Typed objects and typed links reconciled from WayPoint, GitHub, SharePoint and Teams:

  Requirement    req:<REQ-ID>                 (WayPoint)
  SpecDocument   doc:<drive>:<item>           (SharePoint)
  PullRequest    pr:<number>                  (GitHub, the connected repository)
  Issue          issue:<number>               (GitHub)
  ChangeRequest  cr:<CR-ID>                   (WayPoint / Cosmo draft)
  Decision       decision:<source>:<id>       (Teams message, PR review, CR approval)

Links: PullRequest -implements-> Requirement, SpecDocument -specifies-> Requirement,
ChangeRequest -changes-> Requirement, Decision -decides-> (any), Issue/PR -references-> (any),
PullRequest -fixes-> Issue.

`record()` compares a content hash with the stored one; a change emits an impact event listing every
object within two hops, so a requirement edit in WayPoint surfaces the linked PRs, specs and CRs.
Every object carries the access list of its source (SharePoint permissions, WayPoint project members,
the GitHub repository, the Teams reader). Reads return and traverse only objects whose access list
contains one of the caller's Entra principal ids. Unsynced stubs have an empty list: hidden.
"""

from __future__ import annotations

import hashlib
import json
import uuid
import os
import re
from collections import deque
from dataclasses import dataclass
from typing import Any, Iterable

from backend.aios.db import LOCK, conn
from backend.aios.identity import visible
from backend.core.store import append_audit, emit, now

OBJECT_TYPES = ("Requirement", "SpecDocument", "PullRequest", "Issue", "ChangeRequest", "Decision")
LINK_TYPES = ("implements", "references", "specifies", "changes", "decides", "fixes")


def _id_patterns() -> tuple[re.Pattern[str], re.Pattern[str]]:
    """Requirement and CR id formats. Overridable from the environment (no ids are hard-coded)."""
    req = os.environ.get("COSMO_REQ_ID_PATTERN", r"\b(?:REQ-\d{3,}|[A-Z]{2,6}-[A-Z]{2,6}-\d{3,})\b")
    cr = os.environ.get("COSMO_CR_ID_PATTERN", r"\b(?:CR|CRN)-\d{2,}\b")
    return re.compile(req), re.compile(cr)


_FIXES_RE = re.compile(r"\b(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?)\s+#(\d+)\b", re.I)
_DECISION_RE = re.compile(r"\b(decision|decided|we will|agreed|approved|go with|sign(?:ed)?[- ]off)\b", re.I)


@dataclass
class Obj:
    obj_id: str
    obj_type: str
    source: str
    external_ref: str
    title: str = ""
    status: str = ""
    revision: str = ""
    data_class: str = "general"
    url: str = ""
    attrs: dict[str, Any] | None = None
    acl: list[str] | None = None


def extract_ids(text: str) -> dict[str, list[str]]:
    req_rx, cr_rx = _id_patterns()
    text = text or ""
    crs = sorted({m.upper() for m in cr_rx.findall(text)})
    reqs = sorted({m.upper() for m in req_rx.findall(text)} - set(crs))
    fixes = sorted({int(n) for n in _FIXES_RE.findall(text)})
    return {"requirements": reqs, "change_requests": crs, "fixes": [str(n) for n in fixes]}


def _hash(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


# ---------------------------------------------------------------- write side

def record(obj: Obj, content: Any = None) -> dict[str, Any]:
    """Upsert an object. Returns {'changed': bool, 'impact': [...]} — impact only when content changed."""
    if obj.obj_type not in OBJECT_TYPES:
        raise ValueError(f"Unknown object type {obj.obj_type}")
    h = _hash(content if content is not None else [obj.title, obj.status, obj.revision])
    with LOCK, conn() as c:
        prev = c.execute("select content_hash, status, revision from aios_objects where obj_id = ?", (obj.obj_id,)).fetchone()
        c.execute(
            """insert into aios_objects (obj_id, obj_type, source, external_ref, title, status, revision, content_hash,
                                         data_class, url, acl, attrs_json, updated_at)
               values (?,?,?,?,?,?,?,?,?,?,?,?,?)
               on conflict(obj_id) do update set title=excluded.title, status=excluded.status,
                 revision=excluded.revision, content_hash=excluded.content_hash, data_class=excluded.data_class,
                 url=excluded.url, acl=excluded.acl, attrs_json=excluded.attrs_json, updated_at=excluded.updated_at""",
            (obj.obj_id, obj.obj_type, obj.source, obj.external_ref, obj.title[:300], obj.status[:60], obj.revision[:60], h,
             obj.data_class, obj.url[:500], json.dumps(sorted(set(obj.acl or []))), json.dumps(obj.attrs or {}, default=str)[:20000], now()),
        )
        c.commit()
    changed = bool(prev) and prev["content_hash"] != h
    impact: list[dict[str, Any]] = []
    if changed:
        impact = [n for n in neighbourhood(obj.obj_id, depth=2, principal_ids=None)["nodes"] if n["obj_id"] != obj.obj_id]
        if impact:
            emit("ontology", f"{obj.obj_type} {obj.external_ref} changed; {len(impact)} linked object(s) may be impacted",
                 obj_id=obj.obj_id, impacted=[n["obj_id"] for n in impact][:25])
            append_audit("system:ontology", "ontology", "impact_detected", obj.obj_id, "ALLOW",
                         f"{len(impact)} impacted: " + ", ".join(n["obj_id"] for n in impact[:10]))
            what = ("status:" + f"{prev['status']}->{obj.status}" if prev["status"] and prev["status"] != obj.status else
                    "revision:" + f"{prev['revision']}->{obj.revision}" if prev["revision"] and prev["revision"] != obj.revision
                    else "updated")
            with LOCK, conn() as c:
                c.execute("""insert into aios_change_events (event_id, at, obj_id, obj_type, source, title, change, impacted_json, acl)
                             values (?,?,?,?,?,?,?,?,?)""",
                          (uuid.uuid4().hex[:20], now(), obj.obj_id, obj.obj_type, obj.source, obj.title[:200], what[:120],
                           json.dumps([n["obj_id"] for n in impact][:50]), json.dumps(sorted(set(obj.acl or [])))))
                c.commit()
    return {"changed": changed, "new": not prev, "impact": impact}


def link(src: str, dst: str, rel: str, evidence: str = "", source: str = "") -> None:
    if rel not in LINK_TYPES:
        raise ValueError(f"Unknown link type {rel}")
    if src == dst:
        return
    with LOCK, conn() as c:
        c.execute("insert or ignore into aios_links (src, dst, rel, evidence, source, created_at) values (?,?,?,?,?,?)",
                  (src, dst, rel, evidence[:300], source, now()))
        c.commit()


def _ensure_stub(obj_id: str, obj_type: str, source: str, ref: str) -> None:
    """Create a placeholder for a referenced object that has not been synced yet (no content, no data)."""
    with LOCK, conn() as c:
        c.execute("""insert or ignore into aios_objects (obj_id, obj_type, source, external_ref, data_class, updated_at)
                     values (?,?,?,?, 'general', ?)""", (obj_id, obj_type, source, ref, now()))
        c.commit()


def _link_mentions(src_id: str, text: str, default_rel: str, source: str) -> dict[str, list[str]]:
    ids = extract_ids(text)
    for r in ids["requirements"]:
        _ensure_stub(f"req:{r}", "Requirement", "waypoint", r)
        link(src_id, f"req:{r}", default_rel, evidence=r, source=source)
    for cr in ids["change_requests"]:
        _ensure_stub(f"cr:{cr}", "ChangeRequest", "waypoint", cr)
        link(src_id, f"cr:{cr}", "references", evidence=cr, source=source)
    return ids


# ---------------------------------------------------------------- reconcilers (one per tool)

def github_acl() -> list[str]:
    from backend.core.config import get_config

    repo = get_config().github_repo
    return [f"github:{repo}"] if repo else []


def reconcile_pull_request(pr: dict[str, Any], acl: list[str] | None = None) -> dict[str, Any]:
    oid = f"pr:{pr['number']}"
    res = record(Obj(oid, "PullRequest", "github", f"#{pr['number']}", pr.get("title", ""), pr.get("state", ""),
                     (pr.get("head_sha") or "")[:12], "general", pr.get("html_url") or "",
                     {"head_ref": pr.get("head_ref"), "base_ref": pr.get("base_ref"), "draft": pr.get("draft")},
                     acl if acl is not None else github_acl()),
                 content=[pr.get("title"), pr.get("state"), pr.get("head_sha")])
    text = f"{pr.get('title', '')}\n{pr.get('body', '')}\n{pr.get('head_ref', '')}"
    ids = _link_mentions(oid, text, "implements", "github")
    for n in ids["fixes"]:
        _ensure_stub(f"issue:{n}", "Issue", "github", f"#{n}")
        link(oid, f"issue:{n}", "fixes", evidence=f"#{n}", source="github")
    return {**res, "ids": ids}


def reconcile_issue(issue: dict[str, Any], acl: list[str] | None = None) -> dict[str, Any]:
    oid = f"issue:{issue['number']}"
    res = record(Obj(oid, "Issue", "github", f"#{issue['number']}", issue.get("title", ""), issue.get("state", ""),
                     (issue.get("updated_at") or "")[:19], "general", issue.get("html_url") or "", None,
                     acl if acl is not None else github_acl()),
                 content=[issue.get("title"), issue.get("state"), issue.get("body")])
    ids = _link_mentions(oid, f"{issue.get('title', '')}\n{issue.get('body', '')}", "references", "github")
    return {**res, "ids": ids}


def reconcile_requirement(req: dict[str, Any], project_id: str = "", data_class: str = "general",
                          acl: list[str] | None = None) -> dict[str, Any]:
    rid = str(req.get("req_id") or "").upper()
    if not rid:
        return {"changed": False, "new": False, "impact": []}
    content = {k: req.get(k) for k in ("title", "shall_statement", "rationale", "req_type", "verification_status",
                                        "compliance_status", "verification_methods")}
    rev = (str(req.get("updated_at") or "")[:19]) or _hash(content)[:10]
    return record(Obj(f"req:{rid}", "Requirement", "waypoint", rid, str(req.get("title") or ""),
                      str(req.get("compliance_status") or req.get("verification_status") or ""), rev, data_class, "",
                      {"project_id": project_id, "shall": req.get("shall_statement")}, acl or []), content=content)


def reconcile_change_request(cr: dict[str, Any], data_class: str = "general", acl: list[str] | None = None) -> dict[str, Any]:
    cid = str(cr.get("cr_id") or cr.get("id") or "").upper()
    if not cid:
        return {"changed": False, "new": False, "impact": []}
    oid = f"cr:{cid}"
    res = record(Obj(oid, "ChangeRequest", str(cr.get("source") or "waypoint"), cid, str(cr.get("title") or cr.get("reason") or ""),
                     str(cr.get("status") or ""), str(cr.get("revision") or ""), data_class, "", None, acl or []),
                 content=[cr.get("title"), cr.get("status"), cr.get("diff")])
    req = str(cr.get("req_id") or cr.get("requirement_id") or "").upper()
    if req:
        _ensure_stub(f"req:{req}", "Requirement", "waypoint", req)
        link(oid, f"req:{req}", "changes", evidence=req, source="waypoint")
    return res


def reconcile_spec_document(drive_id: str, item_id: str, name: str, revision: str, release_status: str,
                            data_class: str, url: str, text: str, acl: list[str] | None = None) -> dict[str, Any]:
    oid = f"doc:{drive_id}:{item_id}"
    res = record(Obj(oid, "SpecDocument", "sharepoint", f"m365:{drive_id}:{item_id}", name, release_status, revision,
                     data_class, url, None, acl or []), content=[name, revision, release_status])
    ids = _link_mentions(oid, text, "specifies", "sharepoint")
    return {**res, "ids": ids}


def reconcile_teams_message(team_or_chat: str, msg: dict[str, Any], acl: list[str] | None = None) -> dict[str, Any] | None:
    """A Teams message becomes a Decision only if it states one and references a tracked id."""
    text = msg.get("text") or ""
    ids = extract_ids(text)
    if not _DECISION_RE.search(text) or not (ids["requirements"] or ids["change_requests"]):
        return None
    oid = f"decision:teams:{msg.get('id')}"
    res = record(Obj(oid, "Decision", "teams", f"teams:{team_or_chat}:{msg.get('id')}", text[:140], "stated",
                     (msg.get("created") or "")[:19], "general", msg.get("web_url") or "", None, acl or []), content=text)
    for r in ids["requirements"]:
        _ensure_stub(f"req:{r}", "Requirement", "waypoint", r)
        link(oid, f"req:{r}", "decides", evidence=r, source="teams")
    for cr in ids["change_requests"]:
        _ensure_stub(f"cr:{cr}", "ChangeRequest", "waypoint", cr)
        link(oid, f"cr:{cr}", "decides", evidence=cr, source="teams")
    return res


# ---------------------------------------------------------------- read side

def _row(r) -> dict[str, Any]:
    d = dict(r)
    d["attrs"] = json.loads(d.pop("attrs_json") or "{}")
    d["acl"] = json.loads(d.get("acl") or "[]")
    d.pop("content_hash", None)
    return d


def _ok(row, ids: frozenset[str] | None) -> bool:
    return ids is None or visible(json.loads(row["acl"] or "[]"), ids)


def get(obj_id: str, principal_ids: Iterable[str] | None) -> dict[str, Any] | None:
    ids = frozenset(principal_ids) if principal_ids is not None else None
    with conn() as c:
        r = c.execute("select * from aios_objects where obj_id = ?", (obj_id,)).fetchone()
    return _row(r) if r and _ok(r, ids) else None


def neighbourhood(obj_id: str, depth: int = 2, principal_ids: Iterable[str] | None = None) -> dict[str, Any]:
    """BFS over links in both directions. Objects the caller can't see (per their source ACL) are dropped
    and not traversed. principal_ids=None is the internal system view (impact events)."""
    allowed = frozenset(principal_ids) if principal_ids is not None else None
    if allowed is not None:
        with conn() as c:
            root = c.execute("select acl from aios_objects where obj_id = ?", (obj_id,)).fetchone()
        if not root or not _ok(root, allowed):
            return {"root": obj_id, "nodes": [], "edges": []}  # can't see the root: traverse nothing
    seen: dict[str, int] = {obj_id: 0}
    edges: list[dict[str, str]] = []
    q = deque([obj_id])
    with conn() as c:
        while q:
            cur = q.popleft()
            if seen[cur] >= depth:
                continue
            rows = c.execute("select src, dst, rel, evidence, source from aios_links where src = ? or dst = ?", (cur, cur)).fetchall()
            for e in rows:
                other = e["dst"] if e["src"] == cur else e["src"]
                orow = c.execute("select acl from aios_objects where obj_id = ?", (other,)).fetchone()
                if allowed is not None and (not orow or not _ok(orow, allowed)):
                    continue
                edges.append(dict(e))
                if other not in seen:
                    seen[other] = seen[cur] + 1
                    q.append(other)
        nodes = []
        for oid, hop in seen.items():
            r = c.execute("select * from aios_objects where obj_id = ?", (oid,)).fetchone()
            if r and _ok(r, allowed):
                nodes.append({**_row(r), "hops": hop})
    uniq = {(e["src"], e["dst"], e["rel"]): e for e in edges}
    return {"root": obj_id, "nodes": sorted(nodes, key=lambda n: (n["hops"], n["obj_type"])), "edges": list(uniq.values())}


def impact_summary(obj_id: str, principal_ids: Iterable[str]) -> dict[str, list[dict[str, Any]]]:
    hood = neighbourhood(obj_id, 2, principal_ids)
    out: dict[str, list[dict[str, Any]]] = {t: [] for t in OBJECT_TYPES}
    for n in hood["nodes"]:
        if n["obj_id"] != obj_id:
            out[n["obj_type"]].append(n)
    return {k: v for k, v in out.items() if v}


def change_feed(principal_ids: Iterable[str], since: str = "", limit: int = 20) -> list[dict[str, Any]]:
    """Recent changes the caller may see, each with the linked items (also filtered by their source ACLs)
    that may be affected in other tools."""
    ids = frozenset(principal_ids)
    with conn() as c:
        rows = c.execute("select * from aios_change_events where at >= ? order by at desc limit ?", (since or "", limit * 3)).fetchall()
    out = []
    for r in rows:
        if not visible(json.loads(r["acl"] or "[]"), ids):
            continue
        impacted = [o for o in (get(i, ids) for i in json.loads(r["impacted_json"])) if o]
        if not impacted:
            continue
        out.append({"at": r["at"], "obj_id": r["obj_id"], "obj_type": r["obj_type"], "source": r["source"], "title": r["title"],
                    "change": r["change"], "impacted": [{"obj_id": o["obj_id"], "obj_type": o["obj_type"], "source": o["source"],
                                                         "title": o["title"] or o["external_ref"], "url": o["url"]} for o in impacted]})
        if len(out) >= limit:
            break
    return out


def background_check(actor_id: str | None = None) -> dict[str, Any]:
    """Scheduled digital-thread check (EventBridge -> Lambda; locally /api/aios/impact/check): re-reconcile what the
    service can read (GitHub PRs and issues), so changes surface as impact events even when nobody asked."""
    reconciled, errors = 0, []
    try:
        from backend.connectors import github_client

        for pr in github_client.list_pulls("open", 50).get("items", []):
            reconcile_pull_request(pr)
            reconciled += 1
        for it in github_client.list_issues("open", 50).get("items", []):
            reconcile_issue(it)
            reconciled += 1
    except Exception as e:  # a source outage never stops the check
        errors.append(f"github: {type(e).__name__}")
    try:
        from backend.aios.procedural_memory import synth

        retired = synth.retire_expired()
    except Exception:
        retired = 0
    append_audit("system:ontology", "ontology", "background_check", "digital_thread", "ALLOW",
                 f"reconciled {reconciled}; retired procedures {retired}; errors {len(errors)}")
    return {"reconciled": reconciled, "retired_procedures": retired, "errors": errors}


def stats() -> dict[str, Any]:
    with conn() as c:
        objs = {r["obj_type"]: r["n"] for r in c.execute("select obj_type, count(*) n from aios_objects group by obj_type")}
        links = {r["rel"]: r["n"] for r in c.execute("select rel, count(*) n from aios_links group by rel")}
    return {"objects": objs, "links": links}
