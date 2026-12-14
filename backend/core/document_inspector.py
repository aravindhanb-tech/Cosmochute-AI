"""RBAC-checked Document Inspector for Split-Screen Web UI (Levels 1, 2, and 3)."""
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
    with open(DATA_DIR / name, newline="", encoding="utf-8-sig") as f:
        return [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(f)]


def _denied(actor_id: str, team_space: str, resource: str, access_group: str) -> dict[str, Any]:
    detail = f"Policy Gate blocked document preview for '{resource}' (requires '{access_group}')."
    append_audit(actor_id, team_space, "inspect_document", resource, "DENY", detail)
    return {
        "allowed": False,
        "resource": resource,
        "reason": detail,
        "fallback_owner": "CEO / Leadership or Systems / AI Engineer",
    }


def inspect_source(actor_id: str, cite: str) -> dict[str, Any]:
    """Resolve a cited source badge into Level 1 excerpts, Level 2 diffs, and Level 3 embed preview."""
    ident = policy_gate.authorize(actor_id, "inspect_document", cite)
    groups = ident.groups
    params = list_tracked_parameters(groups)
    crs = waypoint.list_change_requests(groups)

    # 1. CAD STEP artifact (Housing_v4.step) or WayPoint CR (CR-302)
    m_cr = CR_RE.search(cite)
    if "Housing_v4.step" in cite or m_cr:
        cr_id = m_cr.group(1).upper() if m_cr else "CR-302"
        cr = next((c for c in crs if c["cr_id"] == cr_id), None)
        step_path = SAMPLES_DIR / "Housing_v4.step"
        raw_step = step_path.read_text("utf-8") if step_path.exists() else ""
        return {
            "allowed": True,
            "kind": "cad_and_cr",
            "doc_id": cr_id,
            "title": cr["title"] if cr else "Housing_v4.step CAD Step Artifact",
            "revision": "v4",
            "status": cr["status"] if cr else "Artifact",
            "access_group": "general",
            "highlighted_excerpt": cr["diff"]["delta_summary"] if cr else "Mass 1845g (+45g vs REQ-089 baseline 1800g), Thermal margin 2.5C",
            "highlight_terms": ["1845", "+45", "2.5C", "REQ-089", cr_id],
            "passages": [{"section": "STEP Header & Metadata", "label": "Housing_v4.step", "text": raw_step}],
            "conflicts": [p for p in params if p["status"] != "Nominal"],
            "related_cr": cr,
            "preview": {"allowed": True, "mode": "parsed_excerpt", "doc_id": "Housing_v4.step"},
        }

    # 2. WayPoint Requirement (REQ-089)
    if "REQ-089" in cite.upper():
        wp = dual_memory.load_waypoint_state()
        wr = next((r for r in wp.get("requirements", []) if r["req_id"] == "REQ-089"), None)
        if not wr or wr.get("access_group", "general") not in groups:
            return _denied(ident.actor_id, ident.team_space, "REQ-089", "general")
        related_cr = next((c for c in crs if c["req_id"] == "REQ-089"), None)
        return {
            "allowed": True,
            "kind": "waypoint_requirement",
            "doc_id": "REQ-089",
            "title": wr["title"],
            "revision": wr["revision"],
            "status": wr["status"],
            "access_group": wr["access_group"],
            "highlighted_excerpt": (
                f"Baseline mass {wr['baseline_mass_g']} g (max {wr['max_mass_g']} g); "
                f"min thermal margin +{wr['min_thermal_margin_c']} C (current +{wr['current_thermal_margin_c']} C)."
            ),
            "highlight_terms": [str(wr["baseline_mass_g"]), str(wr["max_mass_g"]), str(wr["min_thermal_margin_c"])],
            "passages": [
                {
                    "section": f"WayPoint {wr['subsystem']}",
                    "label": "REQ-089",
                    "text": json.dumps(wr, indent=2),
                }
            ],
            "conflicts": [p for p in params if "HSG" in p["param_id"]],
            "related_cr": related_cr,
            "preview": {"allowed": True, "mode": "parsed_excerpt", "doc_id": "REQ-089"},
        }

    # 3. Document (KR-ICD-MECH-001, KR-TN-PWR-003, KR-PLD-SPEC-007)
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
        preview = ms_graph.get_sharepoint_embed_preview(row["file"], doc_id, row["access_group"], groups)
        if preview.get("mode") == "graph_iframe":
            from backend.connectors import sharepoint_client
            live_prev = sharepoint_client.get_embed_preview_url(doc_id)
            if live_prev.get("getUrl"):
                preview["sharepoint_web_url"] = live_prev["getUrl"]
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

    # 4. Kestrel Requirement (KR-PWR-042, KR-SYS-002, KR-PLD-003, ...)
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

    # 5. Durable SOP / Vendor Pricing (SOP-001, VND-001, EXEC-001)
    m_sop = SOP_RE.search(cite)
    if m_sop:
        fact_id = m_sop.group(1).upper()
        sops = json.loads((DATA_DIR / "durable_sops.json").read_text("utf-8")).get("sops", [])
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

    # 6. WayPoint Milestone fallback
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
