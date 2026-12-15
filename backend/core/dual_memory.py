import csv
import json
import sqlite3
from pathlib import Path
from typing import Any

from backend.core.config import DATA_DIR, ROOT_DIR, get_config
from backend.core.store import get_db, list_tracked_parameters, load
from backend.qa.readers import read_document


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(f)]


def _quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


DURABLE_SCHEMA = """
create table requirements (
    req_id text, title text, text text, subsystem text, parent_id text,
    verification_method text, status text, revision text, access_group text
);
create table documents (
    doc_id text, title text, revision text, status text,
    release_date text, access_group text, file text
);
create table sops (
    fact_id text, title text, access_group text, status text,
    revision text, category text, text text
);
create table passages (
    doc_id text, revision text, section text, label text, text text
);
create table quarantine (doc_id text, revision text, section text, text text);
create table synonyms (word text, means text);

create virtual table search using fts5(
    body, display unindexed, cite unindexed, source_id unindexed,
    kind unindexed, status unindexed, access_group unindexed,
    tokenize = 'porter unicode61'
);
"""


class ScopedConnection(sqlite3.Connection):
    """SQLite connection supporting cached scoped spell-fix vocabulary."""


def build_durable_index(groups: tuple[str, ...] | list[str]) -> ScopedConnection:
    """Build in-memory FTS5 Durable Facts index and restrict immediately via fail-closed SQL views."""
    db = sqlite3.connect(":memory:", factory=ScopedConnection)
    db.executescript(DURABLE_SCHEMA)

    reqs = _read_csv(DATA_DIR / "requirements.csv")
    db.executemany(
        "insert into requirements values (:req_id, :title, :text, :subsystem, :parent_id,"
        " :verification_method, :status, :revision, :access_group)",
        reqs,
    )
    for r in reqs:
        db.execute(
            "insert into search values (?,?,?,?,?,?,?)",
            (
                f"{r['req_id']} {r['title']} {r['text']} verification {r['verification_method']}",
                f"{r['req_id']} ({r['title']}): {r['text']} Verified by {r['verification_method']}.",
                f"{r['req_id']} Rev {r['revision']}",
                r["req_id"],
                "requirement",
                r["status"],
                r["access_group"],
            ),
        )

    docs = _read_csv(DATA_DIR / "document_register.csv")
    db.executemany(
        "insert into documents values (:doc_id, :title, :revision, :status,"
        " :release_date, :access_group, :file)",
        docs,
    )
    for d in docs:
        if d["status"] != "Released":
            continue
        cite = f"{d['doc_id']} Rev {d['revision']}"
        reg_line = (
            f"{d['doc_id']} ({d['title']}): current released revision is Rev {d['revision']}, "
            f"released {d['release_date']}."
        )
        db.execute(
            "insert into search values (?,?,?,?,?,?,?)",
            (
                reg_line + " document revision version",
                reg_line,
                cite + ", document register",
                d["doc_id"],
                "register",
                "Released",
                d["access_group"],
            ),
        )
        doc_path = ROOT_DIR / d["file"]
        if not doc_path.exists():
            continue
        passages, dropped = read_document(doc_path)
        for p in passages:
            db.execute(
                "insert into passages values (?,?,?,?,?)",
                (d["doc_id"], d["revision"], p["section"], p["label"], p["text"]),
            )
            where = p["section"] + (f", {p['label']}" if p["label"] else "")
            db.execute(
                "insert into search values (?,?,?,?,?,?,?)",
                (
                    f"{d['doc_id']} {d['title']} {p['section']} {p['text']}",
                    f"{p['section']}, {p['text']}" if p["label"] else p["text"],
                    f"{cite} {where}",
                    d["doc_id"],
                    "document",
                    "Released",
                    d["access_group"],
                ),
            )
        for q in dropped:
            db.execute(
                "insert into quarantine values (?,?,?,?)",
                (d["doc_id"], d["revision"], q["section"], q["text"]),
            )

    sop_path = DATA_DIR / "durable_sops.json"
    if sop_path.exists():
        sops = json.loads(sop_path.read_text("utf-8")).get("sops", [])
        db.executemany(
            "insert into sops values (:fact_id, :title, :access_group, :status, :revision, :category, :text)",
            sops,
        )
        for s in sops:
            if s["status"] != "Released":
                continue
            db.execute(
                "insert into search values (?,?,?,?,?,?,?)",
                (
                    f"{s['fact_id']} {s['title']} {s['category']} {s['text']}",
                    f"{s['fact_id']} ({s['title']}): {s['text']}",
                    f"{s['fact_id']} Rev {s['revision']} (SOP)",
                    s["fact_id"],
                    "sop",
                    s["status"],
                    s["access_group"],
                ),
            )

    wp_path = DATA_DIR / "waypoint_state.json"
    if wp_path.exists():
        wp = json.loads(wp_path.read_text("utf-8"))
        for wr in wp.get("requirements", []):
            if wr.get("status") != "Released":
                continue
            body = (
                f"{wr['req_id']} {wr['title']} {wr['subsystem']} baseline mass {wr['baseline_mass_g']} g "
                f"max {wr['max_mass_g']} g thermal margin {wr['min_thermal_margin_c']} C {wr['linked_doc']}"
            )
            disp = (
                f"{wr['req_id']} ({wr['title']}): Baseline mass {wr['baseline_mass_g']} g "
                f"(max {wr['max_mass_g']} g); minimum thermal margin +{wr['min_thermal_margin_c']} C "
                f"(current +{wr['current_thermal_margin_c']} C)."
            )
            db.execute(
                "insert into search values (?,?,?,?,?,?,?)",
                (body, disp, f"WayPoint {wr['req_id']} Rev {wr['revision']}", wr["req_id"], "waypoint_req", "Released", wr["access_group"]),
            )

    syn_path = ROOT_DIR / "synonyms.csv"
    if syn_path.exists():
        db.executemany("insert into synonyms values (:word, :means)", _read_csv(syn_path))

    allowed = ",".join(_quote(g) for g in groups) or "''"
    db.execute(
        f"create temp view my_search as select rowid as id, body, display, cite, source_id, kind, rank "
        f"from search where status = 'Released' and access_group in ({allowed})"
    )
    db.execute(f"create temp view my_requirements as select * from requirements where access_group in ({allowed})")
    db.execute(f"create temp view my_documents as select * from documents where access_group in ({allowed})")
    db.execute(f"create temp view my_sops as select * from sops where access_group in ({allowed})")
    db.commit()
    return db


def load_waypoint_state() -> dict[str, Any]:
    path = DATA_DIR / "waypoint_state.json"
    if not path.exists():
        return {"milestones": [], "requirements": [], "change_requests": []}
    return json.loads(path.read_text("utf-8"))


def save_waypoint_state(state: dict[str, Any]) -> None:
    (DATA_DIR / "waypoint_state.json").write_text(json.dumps(state, indent=2), "utf-8")


def record_live_event(event_id: str, source: str, event_type: str, artifact: str, payload: dict[str, Any], status: str) -> None:
    from backend.core.store import now
    with get_db() as conn:
        conn.execute(
            """insert or replace into live_context_events
               (event_id, source, event_type, artifact, payload_json, status, created_at)
               values (?, ?, ?, ?, ?, ?, ?)""",
            (event_id, source, event_type, artifact, json.dumps(payload), status, now()),
        )
        conn.commit()


def _github_live_context(groups: tuple[str, ...] | list[str]) -> dict[str, Any]:
    """Open PRs and issues from the connected GitHub repository (engineering roles only)."""
    if "engineering" not in groups:
        return {"configured": False, "repo": None, "error": "not permitted for this role", "open_pulls": [], "open_issues": []}
    from backend.connectors import github_client
    pulls = github_client.list_pulls("open", 20)
    issues = github_client.list_issues("open", 20) if pulls.get("configured") else {"items": []}
    return {
        "configured": pulls.get("configured", False),
        "repo": pulls.get("repo"),
        "error": pulls.get("error") or issues.get("error"),
        "open_pulls": pulls.get("items", []),
        "open_issues": issues.get("items", []),
    }


def dual_memory_snapshot(groups: tuple[str, ...] | list[str]) -> dict[str, Any]:
    """Return scoped Durable Facts and Live Context for Mission Control and Aurora diagnostics."""
    cfg = get_config()
    db = build_durable_index(groups)
    reqs = [
        dict(zip(["req_id", "title", "text", "subsystem", "status", "revision", "access_group"], r))
        for r in db.execute(
            "select req_id, title, text, subsystem, status, revision, access_group from my_requirements"
        ).fetchall()
    ]
    docs = [
        dict(zip(["doc_id", "title", "revision", "status", "release_date", "access_group", "file"], r))
        for r in db.execute("select * from my_documents").fetchall()
    ]
    sops = [
        dict(zip(["fact_id", "title", "access_group", "status", "revision", "category", "text"], r))
        for r in db.execute("select * from my_sops").fetchall()
    ]
    quarantined = [
        dict(zip(["doc_id", "revision", "section", "text"], r))
        for r in db.execute("select * from quarantine").fetchall()
    ]

    wp = load_waypoint_state()
    approvals = [a for a in load("approvals", []) if a["data_class"] in groups]
    with get_db() as conn:
        live_events = [
            {**dict(r), "payload": json.loads(r["payload_json"])}
            for r in conn.execute("select * from live_context_events order by created_at desc limit 20").fetchall()
        ]

    return {
        "backend_driver": "Aurora PostgreSQL + pgvector" if cfg.aurora_enabled else "Local SQLite FTS5 + Vector Emulation (Aurora PG-compatible)",
        "durable_facts": {
            "requirements_count": len(reqs),
            "released_requirements_count": sum(1 for r in reqs if r["status"] == "Released"),
            "documents": docs,
            "sops": sops,
            "quarantined_injections": quarantined,
            "tracked_parameters": list_tracked_parameters(groups),
        },
        "live_context": {
            "waypoint_milestones": wp.get("milestones", []),
            "waypoint_requirements": [r for r in wp.get("requirements", []) if r.get("access_group", "general") in groups],
            "waypoint_change_requests": [c for c in wp.get("change_requests", []) if c.get("access_group", "general") in groups],
            "pending_sharepoint_approvals": [a for a in approvals if a["status"] == "Pending"],
            "github": _github_live_context(groups),
            "live_events": live_events,
        },
    }
