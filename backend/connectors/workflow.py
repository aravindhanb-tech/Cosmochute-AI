"""SharePoint / Power Automate Multi-Stage Approval Workflow with Two-Step Diff Inspection."""
import csv
import re
import shutil
from pathlib import Path
from typing import Any

from backend.connectors import integrations, ms_graph
from backend.core.auth import handle_for
from backend.core.config import DATA_DIR, DOCS_DIR, ROOT_DIR
from backend.core.policy_gate import enforce_human_approver
from backend.core.store import append_audit, emit, load, now, save, user
from backend.qa.readers import read_document

_BASE_DOC_OWNERS: dict[str, dict[str, str]] = {
    "KR-ICD-MECH-001:B": {
        "released_by": "CAD & Mechanical Engineer (System 1)",
        "released_by_handle": "@system1",
        "released_by_email": "system1@cosmochute.com",
        "updated_by": "system1@cosmochute.com (@system1)",
    },
    "KR-ICD-MECH-001:C": {
        "released_by": "Systems / AI Engineer",
        "released_by_handle": "@ai",
        "released_by_email": "ai@cosmochute.com",
        "updated_by": "ai@cosmochute.com (@ai)",
    },
    "KR-TN-PWR-003:A": {
        "released_by": "Avionics & Power Engineer (System 2)",
        "released_by_handle": "@system2",
        "released_by_email": "system2@cosmochute.com",
        "updated_by": "system2@cosmochute.com (@system2)",
    },
    "KR-PLD-SPEC-007:A": {
        "released_by": "CEO / Leadership",
        "released_by_handle": "@ceo",
        "released_by_email": "ceo@cosmochute.com",
        "updated_by": "ceo@cosmochute.com (@ceo)",
    },
}

_CORE_REGISTER_COLS = ["doc_id", "title", "revision", "status", "release_date", "access_group", "file"]

STAGES = {
    "general": [
        ("Mechanical review", "role_3d_cad"),
        ("Systems review", "role_systems_ai"),
        ("Final sign-off", "role_ceo"),
    ],
    "restricted": [
        ("Systems review", "role_systems_ai"),
        ("Final sign-off", "role_ceo"),
    ],
}


def register() -> list[dict[str, str]]:
    with open(DATA_DIR / "document_register.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    owners = {**_BASE_DOC_OWNERS, **load("doc_owners", {})}
    for r in rows:
        meta = owners.get(f"{r['doc_id']}:{r['revision']}", {})
        r["released_by"] = meta.get("released_by", "Systems / AI Engineer")
        r["released_by_handle"] = meta.get("released_by_handle", "@ai")
        r["released_by_email"] = meta.get("released_by_email", "ai@cosmochute.com")
        r["updated_by"] = meta.get("updated_by", "ai@cosmochute.com (@ai)")
    return rows


def write_register(rows: list[dict[str, str]]) -> None:
    clean_rows = [{k: r.get(k, "") for k in _CORE_REGISTER_COLS} for r in rows]
    with open(DATA_DIR / "document_register.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=_CORE_REGISTER_COLS)
        w.writeheader()
        w.writerows(clean_rows)


def read_word_content(user_id: str, doc_id: str, revision: str = "") -> dict[str, Any]:
    """Read an authorized SharePoint document directly into the in-app Word Editor."""
    actor = user(user_id)
    groups = actor["groups"]
    matches = [r for r in register() if r["doc_id"] == doc_id.upper() and (not revision or r["revision"] == revision.upper())]
    row = next((r for r in matches if r["status"] == "Released"), matches[0] if matches else None)
    if not row:
        raise ValueError(f"Document {doc_id} not found")
    if row["access_group"] not in groups:
        raise PermissionError(f"Fail-closed: {actor['role']} is not cleared to edit {doc_id} ({row['access_group']}).")

    file_path = ROOT_DIR / row["file"]
    body_lines: list[str] = []
    if file_path.exists():
        if file_path.suffix.lower() == ".docx":
            from docx import Document
            d = Document(file_path)
            for p in d.paragraphs:
                txt = p.text.strip()
                if txt:
                    body_lines.append(txt)
            for tbl in d.tables:
                for tr in tbl.rows:
                    cells = [c.text.strip() for c in tr.cells if c.text.strip()]
                    if cells:
                        body_lines.append(" | ".join(cells))
        else:
            passages, _ = read_document(file_path)
            for p in passages:
                body_lines.append(f"[{p['section']}] {p['text']}")

    return {
        **row,
        "body_text": "\n\n".join(body_lines) if body_lines else f"1. Specification Summary\n\n{row['title']} ({row['doc_id']} Rev {row['revision']}).",
    }


def save_word_document(
    user_id: str,
    doc_id: str,
    revision: str,
    title: str,
    body_text: str,
    data_class: str = "general",
    route_approval: bool = False,
    mentioned_handles: list[str] | None = None,
) -> dict[str, Any]:
    """Create or edit a real .docx Word document directly inside Microsoft 365 & sync across tools."""
    from io import BytesIO
    from docx import Document

    actor = user(user_id)
    actor_handle = handle_for(actor.get("email", ""), user_id)
    doc_id = doc_id.strip().upper()
    revision = revision.strip().upper()
    clean_title = (title or doc_id).strip()
    if not re.fullmatch(r"KR-[A-Z]+(-[A-Z]+)?-\d{3}", doc_id):
        raise ValueError("Document ID must follow format KR-ICD-MECH-001 or KR-SPEC-001")
    if not re.fullmatch(r"[A-Z]", revision):
        raise ValueError("Revision must be a single letter (e.g. D)")
    if data_class not in STAGES:
        raise ValueError("Access scope must be general or restricted")
    if data_class not in actor["groups"]:
        raise PermissionError(f"Fail-closed: {actor['role']} cannot write {data_class} documents.")

    # Build a real .docx document readable by read_document() and Word
    d = Document()
    d.add_heading(f"{doc_id} Rev {revision} — {clean_title}", level=1)
    tbl = d.add_table(rows=4, cols=2)
    meta_pairs = [("Document", doc_id), ("Title", clean_title), ("Revision", revision), ("Released By", f"{actor['role']} ({actor_handle})")]
    for idx, (k, v) in enumerate(meta_pairs):
        tbl.rows[idx].cells[0].text = k
        tbl.rows[idx].cells[1].text = v

    d.add_paragraph("1. Specification & Engineering Notes")
    for para in (body_text or "").splitlines():
        txt = para.strip()
        if txt:
            d.add_paragraph(txt)
    d.add_paragraph(f"Last updated in Microsoft 365 Word Editor by {actor['role']} ({actor_handle}) at {now()}.")

    buf = BytesIO()
    d.save(buf)
    docx_bytes = buf.getvalue()

    mentions = [m.strip() for m in (mentioned_handles or []) if m.strip()]
    mention_str = f" · Tagged: {' '.join(mentions)}" if mentions else ""

    if route_approval:
        req = submit(user_id, f"{doc_id}_Rev{revision}.docx", docx_bytes, doc_id, revision, data_class, clean_title)
        if mentions:
            ms_graph.send_teams_card(
                team_space=actor.get("team_space", "space_systems_ai"),
                title=f"Word Draft Submitted by {actor_handle}: {doc_id} Rev {revision}",
                summary=f"{actor['role']} submitted {clean_title}{mention_str}",
                action_ref={"type": "doc_approval", "id": req["id"]},
                access_group=data_class,
            )
        return {"ok": True, "mode": "approval_routed", "approval": req, "released_by": f"{actor['role']} ({actor_handle})"}

    # Direct live save to Microsoft 365 SharePoint library + register
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    target_path = DOCS_DIR / f"{doc_id}_Rev{revision}.docx"
    target_path.write_bytes(docx_bytes)
    rel_file = f"docs/{target_path.name}"

    with open(DATA_DIR / "document_register.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    updated = False
    for r in rows:
        if r["doc_id"] == doc_id and r["revision"] == revision:
            r["title"] = clean_title
            r["status"] = "Released"
            r["release_date"] = now()[:10]
            r["access_group"] = data_class
            r["file"] = rel_file
            updated = True
        elif r["doc_id"] == doc_id and r["status"] == "Released":
            r["status"] = "Superseded"
    if not updated:
        rows.append({
            "doc_id": doc_id,
            "title": clean_title,
            "revision": revision,
            "status": "Released",
            "release_date": now()[:10],
            "access_group": data_class,
            "file": rel_file,
        })
    write_register(rows)

    owners = load("doc_owners", {})
    owners[f"{doc_id}:{revision}"] = {
        "released_by": actor["role"],
        "released_by_handle": actor_handle,
        "released_by_email": actor.get("email", user_id),
        "updated_by": f"{actor.get('email', user_id)} ({actor_handle})",
        "updated_at": now(),
    }
    save("doc_owners", owners)

    append_audit(user_id, actor.get("team_space", "default"), "m365_word_save", f"{doc_id}_Rev{revision}", "ALLOW", f"Saved directly to Microsoft 365 by {actor_handle}{mention_str}")
    emit("waypoint", f"Microsoft 365 Word updated {doc_id} Rev {revision} by {actor_handle} — synced with WayPoint & Audit{mention_str}")
    ms_graph.send_teams_card(
        team_space=actor.get("team_space", "space_systems_ai"),
        title=f"Word Doc Updated by {actor_handle}: {doc_id} Rev {revision}",
        summary=f"{actor['role']} saved '{clean_title}' directly in Microsoft 365{mention_str}",
        action_ref={"type": "word_save", "doc_id": doc_id, "revision": revision},
        access_group=data_class,
    )
    return {
        "ok": True,
        "mode": "saved_direct",
        "doc_id": doc_id,
        "revision": revision,
        "file": rel_file,
        "released_by": f"{actor['role']} ({actor_handle})",
    }


def current(doc_id: str) -> dict[str, str] | None:
    return next((r for r in register() if r["doc_id"] == doc_id and r["status"] == "Released"), None)


def submit(author: str, filename: str, data: bytes, doc_id: str, revision: str, data_class: str, title: str = "") -> dict[str, Any]:
    doc_id, revision = doc_id.strip().upper(), revision.strip().upper()
    if not re.fullmatch(r"KR-[A-Z]+(-[A-Z]+)?-\d{3}", doc_id):
        raise ValueError("Document ID should look like KR-ICD-MECH-001")
    if not re.fullmatch(r"[A-Z]", revision):
        raise ValueError("Revision should be a single letter, e.g. D")
    if data_class not in STAGES:
        raise ValueError("Data class must be general or restricted")
    ext = Path(filename).suffix.lower()
    if ext not in (".pdf", ".docx"):
        raise ValueError("Upload a PDF or Word (.docx) file")

    old = current(doc_id)
    if old and revision <= old["revision"]:
        raise ValueError(f"{doc_id} is already at Rev {old['revision']}; the new revision must be later")

    draft_dir = DOCS_DIR / "drafts"
    draft_dir.mkdir(parents=True, exist_ok=True)
    path = draft_dir / f"{doc_id}_Rev{revision}{ext}"
    path.write_bytes(data)
    try:
        read_document(path)
    except Exception as e:
        path.unlink(missing_ok=True)
        raise ValueError(f"Could not read the document: {e}")

    reqs = load("approvals", [])
    req = {
        "id": f"APR-{len(reqs) + 1:03d}",
        "doc_id": doc_id,
        "revision": revision,
        "title": title or (old["title"] if old else doc_id),
        "data_class": data_class,
        "file": str(path.relative_to(ROOT_DIR)).replace("\\", "/"),
        "submitted_by": author,
        "submitted": now(),
        "status": "Pending",
        "stage": 0,
        "inspected_stages": [],
        "stages": [{"name": n, "approver": a, "decision": None} for n, a in STAGES[data_class]],
        "summary": summarise(old, path),
        "replaces": old["revision"] if old else None,
    }
    reqs.append(req)
    save("approvals", reqs)
    actor = user(author)
    append_audit(author, actor.get("team_space", "default"), "submit_revision", f"{doc_id} Rev {revision}", "ALLOW", f"Draft {req['id']} submitted")
    emit("audit", f"{actor['name']} submitted {doc_id} Rev {revision} for approval ({req['id']})")
    notify_next(req)
    return req


def summarise(old: dict[str, str] | None, new_path: Path) -> list[str]:
    """Compare uploaded draft against released revision and summarize table/history diffs."""
    new = {(p["section"], p["label"]): p["text"] for p in read_document(new_path)[0] if p["label"]}
    if not old:
        return ["New document (no released revision to compare with)"]
    prev = {(p["section"], p["label"]): p["text"] for p in read_document(ROOT_DIR / old["file"])[0] if p["label"]}
    out = []
    for key, text in new.items():
        if key not in prev:
            if "Revision history" not in key[0]:
                out.append(f"Added {key[1]}: {text.split(': ', 1)[1]}")
        elif prev[key] != text:
            before = dict(kv.split(": ", 1) for kv in prev[key].split(": ", 1)[1].split("; ") if ": " in kv)
            after = dict(kv.split(": ", 1) for kv in text.split(": ", 1)[1].split("; ") if ": " in kv)
            diffs = [f"{k} {before.get(k)} -> {v}" for k, v in after.items() if before.get(k) != v]
            out.append(f"{key[1]} ({after.get('Location', key[0])}): " + ", ".join(diffs))
    for key in prev:
        if key not in new and "Revision history" not in key[0]:
            out.append(f"Removed {key[1]}")
    note = [t for (s, l), t in new.items() if "Revision history" in s and (s, l) not in prev]
    if note:
        out.insert(0, "Author's note: " + note[-1].split("Description: ")[-1])
    return out or ["No changes found in table values"]


def pending_for(user_id: str) -> list[dict[str, Any]]:
    actor = user(user_id)
    roles = {user_id} | set(actor.get("can_approve_stages", []))
    return [
        r for r in load("approvals", [])
        if r["status"] == "Pending"
        and (r["stages"][r["stage"]]["approver"] in roles or r["stages"][r["stage"]]["name"] in roles)
    ]


def all_requests() -> list[dict[str, Any]]:
    return list(reversed(load("approvals", [])))


def inspect_approval_diff(user_id: str, req_id: str) -> dict[str, Any]:
    """Record two-step diff inspection for a pending document approval stage."""
    reqs = load("approvals", [])
    req = next((r for r in reqs if r["id"] == req_id), None)
    if not req:
        raise ValueError("Approval request not found")
    actor = user(user_id)
    if req["data_class"] not in actor["groups"]:
        raise PermissionError("Fail-closed: you cannot inspect this restricted document")
    key = f"stage_{req['stage']}:{user_id}"
    req.setdefault("inspected_stages", [])
    if key not in req["inspected_stages"]:
        req["inspected_stages"].append(key)
    save("approvals", reqs)
    append_audit(user_id, actor.get("team_space", "default"), "inspect_approval_diff", req_id, "ALLOW", f"Inspected diff at stage {req['stage'] + 1}")
    return req


def decide(user_id: str, req_id: str, action: str, comment: str = "") -> dict[str, Any]:
    reqs = load("approvals", [])
    req = next((r for r in reqs if r["id"] == req_id), None)
    if not req or req["status"] != "Pending":
        raise ValueError("This request is not waiting for a decision")
    stage = req["stages"][req["stage"]]
    enforce_human_approver(user_id, stage["name"], [stage["approver"]])
    if action not in ("approve", "reject"):
        raise ValueError("action must be approve or reject")
    if action == "reject" and not comment.strip():
        raise ValueError("Please add a comment explaining the rejection")

    name = user(user_id)["name"]
    stage.update(decision="Approved" if action == "approve" else "Rejected", by=name, at=now(), comment=comment)
    emit(
        "audit",
        f"{name} {stage['decision'].lower()} {req['doc_id']} Rev {req['revision']} at '{stage['name']}'"
        + (f": {comment}" if comment else ""),
    )

    if action == "reject":
        req["status"] = "Rejected"
        ms_graph.send_teams_card(
            team_space="space_cad_mech",
            title=f"{req['doc_id']} Rev {req['revision']} Rejected",
            summary=f"Rejected at {stage['name']} by {name}: {comment}",
            action_ref={"type": "doc_approval", "id": req["id"]},
            access_group=req["data_class"],
        )
    elif req["stage"] + 1 < len(req["stages"]):
        req["stage"] += 1
        save("approvals", reqs)
        notify_next(req)
        return req
    else:
        req["status"] = "Released"
        save("approvals", reqs)
        release(req)
        return req
    save("approvals", reqs)
    return req


def notify_next(req: dict[str, Any]) -> None:
    s = req["stages"][req["stage"]]
    approver = user(s["approver"])
    ms_graph.send_teams_card(
        team_space=approver.get("team_space", "space_systems_ai"),
        title=f"Approval Needed: {req['doc_id']} Rev {req['revision']}",
        summary=f"{s['name']} (stage {req['stage'] + 1} of {len(req['stages'])}) — Changes: {'; '.join(req['summary'][:2])}",
        action_ref={"type": "doc_approval", "id": req["id"]},
        target_role=s["approver"],
        access_group=req["data_class"],
    )


def release(req: dict[str, Any]) -> None:
    rows = register()
    old = None
    for r in rows:
        if r["doc_id"] == req["doc_id"] and r["status"] == "Released":
            r["status"] = "Superseded"
            old = r
    final = DOCS_DIR / Path(req["file"]).name
    shutil.move(str(ROOT_DIR / req["file"]), final)
    rows.append(
        {
            "doc_id": req["doc_id"],
            "title": req["title"],
            "revision": req["revision"],
            "status": "Released",
            "release_date": now()[:10],
            "access_group": req["data_class"],
            "file": f"docs/{final.name}",
        }
    )
    write_register(rows)
    owners = load("doc_owners", {})
    final_stage = req.get("stages", [])[-1] if req.get("stages") else {}
    approver_id = final_stage.get("approver", "role_ceo")
    approver_obj = user(approver_id)
    app_handle = handle_for(approver_obj.get("email", ""), approver_id)
    sub_obj = user(req.get("submitted_by", "role_3d_cad"))
    sub_handle = handle_for(sub_obj.get("email", ""), sub_obj["user_id"])
    owners[f"{req['doc_id']}:{req['revision']}"] = {
        "released_by": approver_obj["role"],
        "released_by_handle": app_handle,
        "released_by_email": approver_obj.get("email", approver_id),
        "updated_by": f"{sub_obj.get('email', sub_obj['user_id'])} ({sub_handle})",
        "updated_at": now(),
    }
    save("doc_owners", owners)
    req["file"] = f"docs/{final.name}"
    emit(
        "audit",
        f"{req['doc_id']} Rev {req['revision']} RELEASED"
        + (f"; Rev {old['revision']} marked Superseded" if old else ""),
    )
    integrations.on_release(req, old)
