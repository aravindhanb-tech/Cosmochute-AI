"""Persistent state store, SQLite Agentic OS database, and SHA-256 immutable audit ledger."""
import hashlib
import json
import shutil
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.core.config import AGENTIC_DB_PATH, DATA_DIR, DOCS_DIR, ROOT_DIR, SEED_DIR, STATE_DIR

_LOCK = threading.RLock()

AGENTIC_SCHEMA = """
create table if not exists procedural_traces (
    trace_id text primary key,
    role_space text not null,
    intent text not null,
    preconditions_json text not null,
    scrubbed_steps_json text not null,
    postconditions_json text not null,
    schema_hash text not null,
    result_ok integer not null,
    zero_llm_replay integer not null default 0,
    tokens_used integer not null default 0,
    tool_calls integer not null default 0,
    latency_ms real not null default 0.0,
    created_at text not null
);

create table if not exists procedure_nodes (
    proc_id text primary key,
    title text not null,
    intent_pattern text not null,
    keywords_json text not null,
    preconditions_json text not null,
    steps_json text not null,
    postconditions_json text not null,
    schema_hash text not null,
    owner_role text not null,
    access_group text not null default 'general',
    embedding_json text not null,
    hit_count integer not null default 0,
    success_count integer not null default 0,
    pruned_hub integer not null default 0,
    created_at text not null
);

create table if not exists procedure_edges (
    from_proc text not null,
    to_proc text not null,
    condition_key text not null,
    weight real not null default 1.0,
    pruned integer not null default 0,
    primary key (from_proc, to_proc, condition_key)
);

create table if not exists live_context_events (
    event_id text primary key,
    source text not null,
    event_type text not null,
    artifact text not null,
    payload_json text not null,
    status text not null,
    created_at text not null
);

create table if not exists audit_ledger (
    seq integer primary key autoincrement,
    created_at text not null,
    actor_id text not null,
    team_space text not null,
    action text not null,
    resource text not null,
    decision text not null,
    detail text not null,
    prev_hash text not null,
    entry_hash text not null
);

create table if not exists benchmark_runs (
    run_id text primary key,
    created_at text not null,
    cold_tokens integer not null,
    warm_tokens integer not null,
    token_savings_pct real not null,
    cold_tool_calls integer not null,
    warm_tool_calls integer not null,
    tool_savings_pct real not null,
    zero_llm_replay_pct real not null,
    plan_accuracy_pct real not null,
    rbac_exposure_count integer not null,
    audit_coverage_pct real not null,
    details_json text not null
);

create table if not exists tracked_parameters (
    param_id text primary key,
    name text not null,
    subsystem text not null,
    baseline_value real not null,
    current_value real not null,
    limit_value real not null,
    unit text not null,
    source_ref text not null,
    status text not null,
    access_group text not null default 'general',
    updated_at text not null
);

create table if not exists auth_users (
    user_id text primary key,
    email text unique not null,
    password_hash text not null,
    salt text not null,
    role text not null,
    team_space text not null,
    team_space_label text not null,
    entra_role text not null,
    waypoint_role text not null,
    groups_json text not null,
    can_approve_stages_json text not null,
    primary_interface text not null,
    is_active integer not null default 1,
    created_at text not null
);

create table if not exists chat_sessions (
    session_id text primary key,
    user_id text not null,
    title text not null,
    pinned integer not null default 0,
    messages_json text not null,
    created_at text not null,
    updated_at text not null
);

create table if not exists tool_connections (
    user_id text not null,
    tool_id text not null,
    connected integer not null default 0,
    account_email text not null,
    entra_role text not null,
    scopes_json text not null,
    connected_at text,
    primary key (user_id, tool_id)
);

create table if not exists custom_tools (
    tool_id text primary key,
    owner_id text not null,
    name text not null,
    subtitle text not null,
    description text not null,
    endpoint_url text not null default '',
    auth_mode text not null default 'account_sso',
    scopes_json text not null,
    created_at text not null
);

create table if not exists workflows (
    workflow_id text primary key,
    owner_id text not null,
    name text not null,
    description text not null,
    trigger_mode text not null default 'manual',
    active integer not null default 1,
    nodes_json text not null,
    edges_json text not null,
    last_run_at text,
    last_status text,
    created_at text not null,
    updated_at text not null
);

create table if not exists processed_events (
    event_hash text primary key,
    source text not null,
    event_type text not null,
    result_json text not null default '{}',
    created_at text not null
);

create table if not exists session_traces (
    trace_id text primary key,
    actor_id text not null,
    role_space text not null,
    prompt text not null,
    raw_calls_json text not null,
    synthesized_steps_json text not null,
    dead_ends_removed integer not null default 0,
    composed_skill_id text not null default '',
    retrieval_tier text not null default 'none',
    cold_tokens_est integer not null default 0,
    warm_tokens_used integer not null default 0,
    cost_saved_usd real not null default 0.0,
    bedrock_provider text not null default 'zero_llm_replay',
    access_group text not null default 'general',
    result_ok integer not null default 1,
    harness_mode text not null default 'qm_gstack_loop',
    pointer_tokens integer not null default 0,
    cold_tool_calls integer not null default 5,
    warm_tool_calls integer not null default 2,
    recovered_from_miss integer not null default 0,
    shared_from_role text not null default '',
    created_at text not null
);

create table if not exists calendar_events (
    event_id text primary key,
    title text not null,
    meeting_time text not null,
    day_scope text not null default 'Today',
    platform text not null default 'Microsoft Teams',
    organizer text not null,
    access_group text not null default 'general',
    prep_note text not null,
    prep_prompt text not null,
    booked_by text not null default 'system',
    auto_prepared integer not null default 1,
    created_at text not null
);

create table if not exists feedback_logs (
    id text primary key,
    user_id text not null,
    question text not null,
    answer text not null,
    rating text not null,
    sources_json text not null default '[]',
    data_mode text not null default 'Local model – internal data',
    created_at text not null
);

create table if not exists unanswered_questions (
    id text primary key,
    user_id text not null,
    question text not null,
    reason text not null,
    suggested_owner text not null,
    created_at text not null
);
"""


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_db() -> sqlite3.Connection:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(AGENTIC_DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(AGENTIC_SCHEMA)
    # Safe column migration for pre-existing local SQLite databases
    cols = {r["name"] for r in conn.execute("pragma table_info(session_traces)").fetchall()}
    migrations = {
        "harness_mode": "text not null default 'qm_gstack_loop'",
        "pointer_tokens": "integer not null default 0",
        "cold_tool_calls": "integer not null default 5",
        "warm_tool_calls": "integer not null default 2",
        "recovered_from_miss": "integer not null default 0",
        "shared_from_role": "text not null default ''",
    }
    for col, ddl in migrations.items():
        if col not in cols:
            conn.execute(f"alter table session_traces add column {col} {ddl}")
    return conn


def load(name: str, default: Any) -> Any:
    with _LOCK:
        path = STATE_DIR / f"{name}.json"
        if not path.exists():
            return default
        return json.loads(path.read_text("utf-8"))


def save(name: str, value: Any) -> None:
    with _LOCK:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / f"{name}.json").write_text(json.dumps(value, indent=2), "utf-8")


def emit(channel: str, text: str, **extra: Any) -> None:
    """Emit structured event to activity feed (`teams|gitlab|waypoint|index|eventbridge|stepfn|mcp|audit`)."""
    with _LOCK:
        events = load("events", [])
        events.append({"time": now(), "channel": channel, "text": text, **extra})
        save("events", events)


def append_audit(
    actor_id: str,
    team_space: str,
    action: str,
    resource: str,
    decision: str,
    detail: str,
) -> str:
    """Append a tamper-evident hash-chained record under an atomic serialized write lock."""
    with _LOCK:
        ts = now()
        with get_db() as conn:
            conn.execute("begin immediate")
            try:
                row = conn.execute("select entry_hash from audit_ledger order by seq desc limit 1").fetchone()
                prev_hash = row["entry_hash"] if row else ("0" * 64)
                payload = f"{ts}|{actor_id}|{team_space}|{action}|{resource}|{decision}|{detail}|{prev_hash}"
                entry_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
                conn.execute(
                    """insert into audit_ledger
                       (created_at, actor_id, team_space, action, resource, decision, detail, prev_hash, entry_hash)
                       values (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (ts, actor_id, team_space, action, resource, decision, detail, prev_hash, entry_hash),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return entry_hash


def claim_event_idempotency(event_hash: str, source: str, event_type: str) -> tuple[bool, dict[str, Any] | None]:
    """Atomically claim a webhook/event hash; returns (True, None) if new, (False, prior_result) on replay."""
    with _LOCK:
        ts = now()
        with get_db() as conn:
            conn.execute("begin immediate")
            try:
                existing = conn.execute(
                    "select result_json from processed_events where event_hash = ?",
                    (event_hash,),
                ).fetchone()
                if existing:
                    conn.rollback()
                    try:
                        return False, json.loads(existing["result_json"])
                    except Exception:
                        return False, {}
                conn.execute(
                    """insert into processed_events (event_hash, source, event_type, result_json, created_at)
                       values (?, ?, ?, '{}', ?)""",
                    (event_hash, source, event_type, ts),
                )
                conn.commit()
                return True, None
            except sqlite3.IntegrityError:
                conn.rollback()
                return False, {}
            except Exception:
                conn.rollback()
                raise


def record_event_idempotency_result(event_hash: str, result: dict[str, Any]) -> None:
    with _LOCK:
        with get_db() as conn:
            conn.execute(
                "update processed_events set result_json = ? where event_hash = ?",
                (json.dumps(result), event_hash),
            )
            conn.commit()


def verify_audit_chain() -> tuple[bool, int]:
    """Verify every SHA-256 hash link in the immutable audit ledger."""
    with get_db() as conn:
        rows = conn.execute("select * from audit_ledger order by seq asc").fetchall()
    prev = "0" * 64
    for r in rows:
        payload = (
            f"{r['created_at']}|{r['actor_id']}|{r['team_space']}|"
            f"{r['action']}|{r['resource']}|{r['decision']}|{r['detail']}|{prev}"
        )
        expected = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        if r["prev_hash"] != prev or r["entry_hash"] != expected:
            return False, len(rows)
        prev = r["entry_hash"]
    return True, len(rows)


def audit_entries(limit: int = 80) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute("select * from audit_ledger order by seq desc limit ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def users() -> list[dict[str, Any]]:
    return json.loads((DATA_DIR / "users.json").read_text("utf-8"))["users"]


def user(user_id: str) -> dict[str, Any]:
    for u in users():
        if u["user_id"] == user_id:
            return u
    raise KeyError(f"unknown user {user_id}")


def seed_tracked_parameters() -> None:
    """Seed SpaceX-style numeric engineering parameters tracked across CAD, WayPoint, and ICDs."""
    rows = [
        ("PRM-HSG-MASS", "Avionics Housing Mass", "MECH", 1800.0, 1800.0, 1825.0, "g", "WayPoint REQ-089 Rev C", "Nominal", "general"),
        ("PRM-HSG-THM", "Housing Thermal Conduction Margin", "THM", 5.0, 5.2, 5.0, "C", "WayPoint REQ-089 Rev C", "Nominal", "general"),
        ("PRM-ROVER-MASS", "Total Rover Mass Limit", "SYS", 45.0, 42.4, 45.0, "kg", "KR-SYS-002 Rev B", "Nominal", "general"),
        ("PRM-F25-TRQ", "Motor Mount Fastener F-25 Torque", "MECH", 6.0, 6.0, 6.5, "Nm", "KR-ICD-MECH-001 Rev C", "Nominal", "general"),
        ("PRM-F24-TRQ", "Wheel Hub Fastener F-24 Torque", "MECH", 3.5, 3.5, 3.5, "Nm", "KR-ICD-MECH-001 Rev C", "Nominal", "general"),
        ("PRM-COM-RATE", "Science Downlink Rate", "COM", 256.0, 256.0, 256.0, "kbps", "KR-COM-005 Rev A", "Nominal", "general"),
        ("PRM-ORCHID-MASS", "ORCHID Payload Mass Allocation", "PLD", 3.2, 3.2, 3.2, "kg", "KR-PLD-003 Rev A", "Nominal", "restricted"),
        ("PRM-ORCHID-PWR", "ORCHID Peak Power Cap", "PLD", 18.0, 18.0, 18.0, "W", "KR-PLD-001 Rev A", "Nominal", "restricted"),
    ]
    ts = now()
    with get_db() as conn:
        for r in rows:
            conn.execute(
                """insert or replace into tracked_parameters
                   (param_id, name, subsystem, baseline_value, current_value, limit_value, unit, source_ref, status, access_group, updated_at)
                   values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (*r, ts),
            )
        conn.commit()


def list_tracked_parameters(groups: tuple[str, ...] | list[str]) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute("select * from tracked_parameters order by param_id asc").fetchall()
    return [dict(r) for r in rows if r["access_group"] in groups]


def update_tracked_parameter(param_id: str, current_value: float, status: str, source_ref: str | None = None) -> None:
    with get_db() as conn:
        if source_ref:
            conn.execute(
                "update tracked_parameters set current_value = ?, status = ?, source_ref = ?, updated_at = ? where param_id = ?",
                (current_value, status, source_ref, now(), param_id),
            )
        else:
            conn.execute(
                "update tracked_parameters set current_value = ?, status = ?, updated_at = ? where param_id = ?",
                (current_value, status, now(), param_id),
            )
        conn.commit()


def record_feedback(
    user_id: str,
    question: str,
    answer: str,
    rating: str,
    sources: list[str] | None = None,
    data_mode: str = "Local model – internal data",
) -> dict[str, Any]:
    if rating not in ("up", "down"):
        raise ValueError("rating must be up or down")
    fid = f"FB-{uuid.uuid4().hex[:10].upper()}"
    ts = now()
    with _LOCK:
        with get_db() as conn:
            conn.execute(
                """insert into feedback_logs (id, user_id, question, answer, rating, sources_json, data_mode, created_at)
                   values (?, ?, ?, ?, ?, ?, ?, ?)""",
                (fid, user_id, question[:500], answer[:1000], rating, json.dumps(sources or []), data_mode, ts),
            )
            conn.commit()
    return {"ok": True, "id": fid, "rating": rating, "created_at": ts}


def record_unanswered_question(user_id: str, question: str, reason: str, suggested_owner: str) -> None:
    qid = f"UNANS-{uuid.uuid4().hex[:10].upper()}"
    with _LOCK:
        with get_db() as conn:
            conn.execute(
                """insert or ignore into unanswered_questions (id, user_id, question, reason, suggested_owner, created_at)
                   values (?, ?, ?, ?, ?, ?)""",
                (qid, user_id, question[:500], reason, suggested_owner, now()),
            )
            conn.commit()


def feedback_summary() -> dict[str, Any]:
    with get_db() as conn:
        fbs = [dict(r) for r in conn.execute("select * from feedback_logs order by created_at desc limit 50").fetchall()]
        unans = [dict(r) for r in conn.execute("select * from unanswered_questions order by created_at desc limit 50").fetchall()]
    return {
        "thumbs_up": sum(1 for f in fbs if f["rating"] == "up"),
        "thumbs_down": sum(1 for f in fbs if f["rating"] == "down"),
        "feedback_logs": fbs,
        "unanswered_questions": unans,
    }


def ensure_initialized() -> None:
    """Initialize baseline state and seed procedural memory on first boot."""
    with _LOCK:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (DOCS_DIR / "drafts").mkdir(parents=True, exist_ok=True)
        if not (STATE_DIR / "repo.json").exists():
            from backend.connectors import gitflow
            gitflow.init_repo()
        with get_db() as conn:
            count = conn.execute("select count(*) from procedure_nodes").fetchone()[0]
            pcount = conn.execute("select count(*) from tracked_parameters").fetchone()[0]
            ucount = conn.execute("select count(*) from auth_users").fetchone()[0]
            wcount = conn.execute("select count(*) from workflows").fetchone()[0]
        if count == 0:
            from backend.core.memorable_engine import seed_baseline_procedures
            seed_baseline_procedures()
        if pcount == 0:
            seed_tracked_parameters()
        if ucount == 0:
            from backend.core.auth import seed_auth_users
            seed_auth_users()
        if wcount == 0:
            from backend.core.automations import seed_default_workflows
            seed_default_workflows()


def reset() -> None:
    """Restore clean seed pack, WayPoint state, GitLab repo, and baseline DB tables."""
    with _LOCK:
        for d in (DATA_DIR, DOCS_DIR):
            shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(SEED_DIR / "data", DATA_DIR, dirs_exist_ok=True)
        shutil.copytree(SEED_DIR / "docs", DOCS_DIR, dirs_exist_ok=True)
        (DOCS_DIR / "drafts").mkdir(parents=True, exist_ok=True)

        STATE_DIR.mkdir(parents=True, exist_ok=True)
        for item in list(STATE_DIR.iterdir()):
            if item.name == AGENTIC_DB_PATH.name or item.name.startswith(AGENTIC_DB_PATH.name):
                continue
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink(missing_ok=True)

        with get_db() as conn:
            for tbl in (
                "procedural_traces",
                "procedure_nodes",
                "procedure_edges",
                "live_context_events",
                "audit_ledger",
                "benchmark_runs",
                "tracked_parameters",
                "auth_users",
                "chat_sessions",
                "tool_connections",
                "custom_tools",
                "workflows",
                "processed_events",
                "session_traces",
                "calendar_events",
                "feedback_logs",
                "unanswered_questions",
            ):
                conn.execute(f"delete from {tbl}")
            conn.commit()

        from backend.connectors import gitflow
        from backend.core.auth import seed_auth_users
        from backend.core.automations import seed_default_workflows
        from backend.core.memorable_engine import seed_baseline_procedures
        gitflow.init_repo()
        seed_baseline_procedures()
        seed_tracked_parameters()
        seed_auth_users()
        seed_default_workflows()
        append_audit("system", "platform", "reset", "workspace", "ALLOW", "Reset workspace to baseline Kestrel KR-1 + Agentic OS seed")
        emit("audit", "Reset Agentic OS to clean baseline pack and seeded procedure graph")
