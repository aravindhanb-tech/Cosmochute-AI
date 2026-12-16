import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any

from backend.core.store import append_audit, emit, get_db, now, users

_EPHEMERAL_SECRET = secrets.token_bytes(32)


def _secret() -> bytes:
    """HMAC key for Cosmo session tokens: SESSION_SECRET from the environment/.env, read at call time.
    Without one, a random per-process key is used (sessions end on restart) - never a value from the repo."""
    from backend.core.config import load_env

    load_env()
    val = os.environ.get("SESSION_SECRET", "").strip()
    return val.encode("utf-8") if val else _EPHEMERAL_SECRET

def seed_auth_users() -> None:
    """Sync role metadata (groups, team space, approval stages) into `auth_users`.

    There are no static accounts: no emails, no passwords. People sign in with Microsoft and are
    the single signed-in principal; permissions come from the connected tools. Credential columns are kept empty, and any
    credentials left from older demo seeds are wiped."""
    ts = now()
    primary_ids = []
    with get_db() as conn:
        cols = {r["name"] for r in conn.execute("pragma table_info(auth_users)").fetchall()}
        if "display_name" not in cols:
            conn.execute("alter table auth_users add column display_name text")
        for u in users():
            if not u.get("is_primary_role", False):
                continue
            uid = u["user_id"]
            primary_ids.append(uid)
            conn.execute(
                """insert into auth_users
                   (user_id, email, password_hash, salt, role, team_space, team_space_label,
                    entra_role, waypoint_role, groups_json, can_approve_stages_json, primary_interface, is_active, created_at)
                   values (?, ?, '', '', ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                   on conflict(user_id) do update set
                     email = excluded.email, password_hash = '', salt = '', display_name = null,
                     role = excluded.role, team_space = excluded.team_space, team_space_label = excluded.team_space_label,
                     entra_role = excluded.entra_role, waypoint_role = excluded.waypoint_role, groups_json = excluded.groups_json,
                     can_approve_stages_json = excluded.can_approve_stages_json, primary_interface = excluded.primary_interface""",
                (uid, uid, u["role"], u["team_space"], u["team_space_label"], u["entra_role"], u["waypoint_role"],
                 json.dumps(u["groups"]), json.dumps(u.get("can_approve_stages", [])), u["primary_interface"], ts),
            )
        if primary_ids:
            placeholders = ",".join("?" for _ in primary_ids)
            conn.execute(f"delete from auth_users where user_id not in ({placeholders})", tuple(primary_ids))
        conn.commit()


def handle_for(email: str, user_id: str) -> str:
    """Role handle such as @systems_ai. Never derived from a person's address."""
    return f"@{user_id.replace('role_', '')}"


def public_role_directory() -> list[dict[str, Any]]:
    """Return non-sensitive role workspace metadata from the DB (never exposes passcodes/hashes)."""
    seed_auth_users()
    with get_db() as conn:
        rows = conn.execute("select * from auth_users where is_active = 1 order by rowid asc").fetchall()
    return [
        {
            "user_id": r["user_id"],
            "handle": handle_for("", r["user_id"]),
            "email": "",
            "name": r["role"],
            "role": r["role"],
            "team_space": r["team_space"],
            "team_space_label": r["team_space_label"],
            "primary_interface": r["primary_interface"],
            "entra_role": r["entra_role"],
            "waypoint_role": r["waypoint_role"],
            "groups": json.loads(r["groups_json"]),
        }
        for r in rows
    ]


def issue_token(user_obj: dict[str, Any], ttl_seconds: int = 28800, extra_claims: dict[str, Any] | None = None) -> str:
    payload = {
        "sub": user_obj["user_id"],
        "role": user_obj["role"],
        "team_space": user_obj["team_space"],
        "exp": int(time.time()) + ttl_seconds,
        **(extra_claims or {}),
    }
    b64 = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
    sig = hmac.new(_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_token(token: str) -> dict[str, Any] | None:
    try:
        b64, sig = token.split(".", 1)
        expected = hmac.new(_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8"))
        if payload.get("exp", 0) < time.time():
            return None
        return payload
    except Exception:
        return None
