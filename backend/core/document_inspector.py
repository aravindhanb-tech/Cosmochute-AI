import csv
import json
import re
from typing import Any

from backend.connectors import ms_graph, waypoint, workflow
from backend.core import dual_memory, policy_gate
from backend.core.config import DATA_DIR, ROOT_DIR, SAMPLES_DIR
from backend.core.store import append_audit, list_tracked_parameters
from backend.qa.readers import read_document

DOC_RE = re.compile(r"\b(KR-[A-Z]{2,4}-[A-Z]{2,5}-\d{3})\b", re.I)
REQ_RE = re.compile(r"\b(KR-[A-Z]{2,4}-\d{3}|REQ-\d{3})\b", re.I)
SOP_RE = re.compile(r"\b((?:SOP|VND|EXEC)-\d{3})\b", re.I)
CR_RE = re.compile(r"\b(CR-\d{3})\b", re.I)


def _read_csv(name: str) -> list[dict[str, str]]:
    if not (DATA_DIR / name).exists():
        return []
    with open(DATA_DIR / name, newline="", encoding="utf-8-sig") as f:
        return [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(f)]


def _denied(actor_id: str, team_space: str, resource: str, access_group: str) -> dict[str, Any]:
    detail = f"Policy Gate blocked document preview for '{resource}' (requires '{access_group}')."
    append_audit(actor_id, team_space, "inspect_document", resource, "DENY", detail)
    return {
        "allowed": False,
        "resource": resource,
        "reason": detail,
        "fallback_owner": "the source tool's owner",
    }


def _inspect_local(actor_id: str, cite: str) -> dict[str, Any]:
    """A document added in Cosmo: shown only when the document's own access list includes the signed-in user."""
    from backend.aios import identity
    from backend.aios.db import conn

    ids = set(identity.resolve_principal(actor_id).ids)
    with conn() as c:
        rows = c.execute("select * from aios_chunks where source = 'local' and source_ref = ? order by section, chunk_seq",
                         (cite,)).fetchall()
    allowed = [r for r in rows if ids & set(json.loads(r["acl"] or "[]"))]
    if not allowed:
        append_audit(actor_id, "aios", "inspect_document", cite, "DENY", "not on the document's access list")
        return {"allowed": False, "resource": cite, "reason": "This document is restricted and you are not on its access list.",
                "fallback_owner": "the document owner"}
    head = allowed[0]
    append_audit(actor_id, "aios", "inspect_document", cite, "ALLOW", f"{len(allowed)} passage(s)")
    return {
        "allowed": True,
        "kind": "document",
        "doc_id": head["doc_id"],
        "title": head["title"],
        "revision": head["revision"],
        "status": head["release_status"].title(),
        "access_group": head["data_class"],
        "highlighted_excerpt": "",
        "highlight_terms": [],
        "passages": [{"section": r["section"], "label": "", "text": r["text"]} for r in allowed],
        "conflicts": [],
        "related_cr": None,
        "preview": {"allowed": True, "mode": "parsed_excerpt", "doc_id": head["doc_id"]},
    }


def _inspect_waypoint_doc(actor_id: str, cite: str) -> dict[str, Any]:
    """A document stored in WayPoint: shown only while the user can still open it in WayPoint."""
    from backend.aios import waypoint_docs
    from backend.aios.db import conn

    visible = waypoint_docs.visible_ids(actor_id)
    with conn() as c:
        rows = c.execute("select * from aios_chunks where source = 'waypoint' and source_ref = ? order by section, chunk_seq",
                         (cite,)).fetchall()
    allowed = [r for r in rows if visible & set(json.loads(r["acl"] or "[]"))]
    if not allowed:
        append_audit(actor_id, "aios", "inspect_document", cite, "DENY", "not openable in WayPoint for this user")
        return {"allowed": False, "resource": cite, "reason": "You can't open this document in WayPoint.",
                "fallback_owner": "the WayPoint project owner"}
    head = allowed[0]
    append_audit(actor_id, "aios", "inspect_document", cite, "ALLOW", f"{len(allowed)} passage(s) from WayPoint")
    return {
        "allowed": True, "kind": "document", "doc_id": head["doc_id"], "title": head["title"], "revision": head["revision"],
        "status": head["release_status"].title(), "access_group": head["data_class"], "highlighted_excerpt": "",
        "highlight_terms": [], "passages": [{"section": r["section"], "label": "", "text": r["text"]} for r in allowed],
        "conflicts": [], "related_cr": None, "preview": {"allowed": True, "mode": "parsed_excerpt", "doc_id": head["doc_id"]},
    }


def inspect_source(actor_id: str, cite: str) -> dict[str, Any]:
    """Resolve a cited source badge into Level 1 excerpts, Level 2 diffs, and Level 3 embed preview."""
    if cite.startswith(("m365:", "teams:")):
        from backend.connectors import m365_client

        return m365_client.inspect(actor_id, cite)
    if cite.startswith("wpdoc:"):
        return _inspect_waypoint_doc(actor_id, cite)
    if cite.startswith("local:"):
        return _inspect_local(actor_id, cite)
    ident = policy_gate.authorize(actor_id, "inspect_document", cite)
    groups = ident.groups
    params = list_tracked_parameters(groups)
    crs = waypoint.list_change_requests(groups)

    m_cr = CR_RE.search(cite)
    if m_cr:
        cr_id = m_cr.group(1).upper()
        cr = next((c for c in crs if c["cr_id"] == cr_id), None)
        if not cr:
            return {"allowed": False, "resource": cr_id, "reason": f"{cr_id} was not found in WayPoint."}
        return {
            "allowed": True,
            "kind": "cad_and_cr",
            "doc_id": cr_id,
            "title": cr["title"],
            "revision": cr.get("revision", ""),
            "status": cr["status"],
            "access_group": cr.get("access_group", "general"),
            "highlighted_excerpt": (cr.get("diff") or {}).get("delta_summary", ""),
            "highlight_terms": [cr_id, cr.get("req_id", "")],
            "passages": [{"section": "Change request", "label": cr_id, "text": json.dumps(cr.get("diff") or {}, indent=2)}],
            "conflicts": [p for p in params if p["status"] != "Nominal"],
            "related_cr": cr,
            "preview": {"allowed": True, "mode": "parsed_excerpt", "doc_id": cr_id},
        }

    m_req = re.search(r"\b(REQ-\d{3,}|[A-Z]{2,6}-[A-Z]{2,6}-\d{3,})\b", cite.upper())
    wp = dual_memory.load_waypoint_state()
    wr = next((r for r in wp.get("requirements", []) if m_req and str(r.get("req_id", "")).upper() == m_req.group(1)), None)
    if wr:
        rid = str(wr["req_id"])
        related_cr = next((c for c in crs if c.get("req_id") == rid), None)
        text = wr.get("shall_statement") or wr.get("text") or wr.get("description") or ""
        return {
            "allowed": True,
            "kind": "waypoint_requirement",
            "doc_id": rid,
            "title": wr.get("title", rid),
            "revision": wr.get("revision", ""),
            "status": wr.get("status", ""),
            "access_group": wr.get("access_group", "general"),
            "highlighted_excerpt": text,
            "highlight_terms": [rid],
            "passages": [{"section": f"WayPoint {wr.get('subsystem', '')}".strip(), "label": rid, "text": json.dumps(wr, indent=2)}],
            "conflicts": [],
            "related_cr": related_cr,
            "preview": {"allowed": True, "mode": "parsed_excerpt", "doc_id": rid},
        }

    m_doc = DOC_RE.search(cite)
    if m_doc:
        doc_id = m_doc.group(1).upper()
        reg_rows = [r for r in _read_csv("document_register.csv") if r["doc_id"] == doc_id]
        row = next((r for r in reg_rows if r["status"] == "Released"), reg_rows[0] if reg_rows else None)
        if not row:
            return _denied(ident.actor_id, ident.team_space, doc_id, "restricted")
        if row["access_group"] not in groups:
            return _denied(ident.actor_id, ident.team_space, doc_id, row["access_group"])

        doc_path = ROOT_DIR / row["file"]
        passages, _ = read_document(doc_path) if doc_path.exists() else ([], [])
        item_match = re.search(r"\b(F-\d{2})\b", cite)
        sec_match = re.search(r"\b(s\d+[^,]*)", cite)
        needle = item_match.group(1) if item_match else (sec_match.group(1) if sec_match else "")
        highlighted = next(
            (p["text"] for p in passages if needle and (needle in p["label"] or needle in p["section"] or needle in p["text"])),
            passages[0]["text"] if passages else row["title"],
        )
        pending_doc = next((d for d in workflow.all_requests() if d["doc_id"] == doc_id and d["status"] == "Pending"), None)
        preview = ms_graph.local_document_preview(row["file"], doc_id, row["access_group"], groups)
        return {
            "allowed": True,
            "kind": "sharepoint_document",
            "tool_name": "Microsoft 365 (SharePoint)",
            "doc_id": doc_id,
            "title": row["title"],
            "revision": row["revision"],
            "status": row["status"],
            "release_date": row["release_date"],
            "released_by": row.get("released_by", "Engineering Lead"),
            "updated_by": row.get("updated_by", row.get("released_by", "")),
            "access_group": row["access_group"],
            "highlighted_excerpt": highlighted,
            "highlight_terms": [t for t in [needle, "6.0", "6.5", "3.5", "52", "41%", "40%"] if t and t in highlighted],
            "passages": passages[:40],
            "conflicts": [p for p in params if doc_id in p["source_ref"] or p["status"] != "Nominal"],
            "related_approval": pending_doc,
            "preview": preview,
        }

    m_req = REQ_RE.search(cite)
    if m_req:
        req_id = m_req.group(1).upper()
        req_rows = [r for r in _read_csv("requirements.csv") if r["req_id"] == req_id]
        row = next((r for r in req_rows if r["status"] == "Released"), req_rows[0] if req_rows else None)
        if not row:
            return _denied(ident.actor_id, ident.team_space, req_id, "restricted")
        if row["access_group"] not in groups:
            return _denied(ident.actor_id, ident.team_space, req_id, row["access_group"])
        return {
            "allowed": True,
            "kind": "requirement",
            "doc_id": req_id,
            "title": row["title"],
            "revision": row["revision"],
            "status": row["status"],
            "access_group": row["access_group"],
            "highlighted_excerpt": f"{row['req_id']} ({row['title']}): {row['text']} Verified by {row['verification_method']}.",
            "highlight_terms": [row["req_id"], row["verification_method"]],
            "passages": [
                {
                    "section": f"Subsystem {row['subsystem']}",
                    "label": row["req_id"],
                    "text": f"{row['text']} (Parent: {row['parent_id'] or 'Top-Level'}, Verification: {row['verification_method']})",
                }
            ],
            "conflicts": [p for p in params if req_id in p["source_ref"]],
            "preview": {"allowed": True, "mode": "parsed_excerpt", "doc_id": req_id},
        }

    m_sop = SOP_RE.search(cite)
    if m_sop:
        fact_id = m_sop.group(1).upper()
        sop_file = DATA_DIR / "durable_sops.json"
        sops = json.loads(sop_file.read_text("utf-8")).get("sops", []) if sop_file.exists() else []
        sop = next((s for s in sops if s["fact_id"] == fact_id), None)
        if not sop or sop["access_group"] not in groups:
            return _denied(ident.actor_id, ident.team_space, fact_id, sop["access_group"] if sop else "restricted")
        return {
            "allowed": True,
            "kind": "durable_sop",
            "doc_id": sop["fact_id"],
            "title": sop["title"],
            "revision": sop["revision"],
            "status": sop["status"],
            "access_group": sop["access_group"],
            "highlighted_excerpt": sop["text"],
            "highlight_terms": ["$14,800", "1800 g", "1825 g", "+5.0 C"],
            "passages": [{"section": sop["category"], "label": sop["fact_id"], "text": sop["text"]}],
            "conflicts": [],
            "preview": {"allowed": True, "mode": "parsed_excerpt", "doc_id": sop["fact_id"]},
        }

    if "MS-" in cite.upper():
        ms_list = waypoint.list_milestones(groups)
        ms = next((m for m in ms_list if m["milestone_id"] in cite.upper()), None)
        if ms:
            return {
                "allowed": True,
                "kind": "milestone",
                "doc_id": ms["milestone_id"],
                "title": ms["title"],
                "revision": "Live",
                "status": ms["status"],
                "access_group": "general",
                "highlighted_excerpt": ms["summary"],
                "highlight_terms": ms["linked_reqs"],
                "passages": [{"section": "WayPoint Milestone", "label": ms["due_date"], "text": ms["summary"]}],
                "conflicts": [p for p in params if p["status"] != "Nominal"],
                "preview": {"allowed": True, "mode": "parsed_excerpt", "doc_id": ms["milestone_id"]},
            }

    return _denied(ident.actor_id, ident.team_space, cite, "restricted")
