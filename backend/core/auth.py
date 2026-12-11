"""Role-Based Authentication & Signed Session Tokens backed by DB (`auth_users` table)."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any

from backend.core.store import append_audit, emit, get_db, now, users

_SECRET = os.environ.get("SESSION_SECRET", "cosmochute-agentic-os-dev-secret-2026").encode("utf-8")

_DEFAULT_PASSCODES: dict[str, str] = {
    "role_systems_ai": os.environ.get("PASSCODE_ROLE_AI", "ai123"),
    "role_3d_cad": os.environ.get("PASSCODE_ROLE_SYSTEM1", "system123"),
    "role_system2": os.environ.get("PASSCODE_ROLE_SYSTEM2", "system123"),
    "role_system3": os.environ.get("PASSCODE_ROLE_SYSTEM3", "system123"),
    "role_ceo": os.environ.get("PASSCODE_ROLE_CEO", "ceo123"),
    "role_cto": os.environ.get("PASSCODE_ROLE_CTO", "cto123"),
    "role_coo": os.environ.get("PASSCODE_ROLE_COO", "coo123"),
}


def _hash_password(passcode: str, salt_hex: str) -> str:
    digest = hashlib.pbkdf2_hmac("sha256", passcode.strip().encode("utf-8"), bytes.fromhex(salt_hex), 100_000)
    return digest.hex()


def seed_auth_users() -> None:
    """Seed all primary @cosmochute.com role accounts and PBKDF2-HMAC-SHA256 hashes into the DB."""
    ts = now()
    primary_ids = set()
    with get_db() as conn:
        for u in users():
            if not u.get("is_primary_role", False):
                continue
            uid = u["user_id"]
            primary_ids.add(uid)
            email = u.get("email", f"{uid}@cosmochute.com").lower()
            existing = conn.execute("select user_id, email from auth_users where user_id = ?", (uid,)).fetchone()
            if existing and existing["email"].lower() == email:
                continue
            salt_hex = secrets.token_hex(16)
            raw_code = _DEFAULT_PASSCODES.get(uid, "Cosmo-2026!")
            pw_hash = _hash_password(raw_code, salt_hex)
            conn.execute(
                """insert or replace into auth_users
                   (user_id, email, password_hash, salt, role, team_space, team_space_label,
                    entra_role, waypoint_role, groups_json, can_approve_stages_json, primary_interface, is_active, created_at)
                   values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
                (
                    uid,
                    email,
                    pw_hash,
                    salt_hex,
                    u["role"],
                    u["team_space"],
                    u["team_space_label"],
                    u["entra_role"],
                    u["waypoint_role"],
                    json.dumps(u["groups"]),
                    json.dumps(u.get("can_approve_stages", [])),
                    u["primary_interface"],
                    ts,
                ),
            )
        # Remove obsolete non-primary seed accounts (e.g., legacy @cosmochute.io interns) from auth_users
        if primary_ids:
            placeholders = ",".join("?" for _ in primary_ids)
            conn.execute(f"delete from auth_users where user_id not in ({placeholders})", tuple(primary_ids))
        conn.commit()


def handle_for(email: str, user_id: str) -> str:
    local = (email or "").split("@")[0].strip().lower()
    if local:
        return f"@{local}"
    return f"@{user_id.replace('role_', '')}"


def public_role_directory() -> list[dict[str, Any]]:
    """Return non-sensitive role workspace metadata from the DB (never exposes passcodes/hashes)."""
    seed_auth_users()
    with get_db() as conn:
        rows = conn.execute("select * from auth_users where is_active = 1 order by rowid asc").fetchall()
    return [
        {
            "user_id": r["user_id"],
            "handle": handle_for(r["email"], r["user_id"]),
            "email": r["email"],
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


def issue_token(user_obj: dict[str, Any], ttl_seconds: int = 28800) -> str:
    payload = {
        "sub": user_obj["user_id"],
        "role": user_obj["role"],
        "team_space": user_obj["team_space"],
        "exp": int(time.time()) + ttl_seconds,
    }
    b64 = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
    sig = hmac.new(_SECRET, b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_token(token: str) -> dict[str, Any] | None:
    try:
        b64, sig = token.split(".", 1)
        expected = hmac.new(_SECRET, b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8"))
        if payload.get("exp", 0) < time.time():
            return None
        return payload
    except Exception:
        return None


def login(identifier: str, passcode: str) -> dict[str, Any]:
    """Authenticate by email or role_id against the seeded `auth_users` DB table."""
    seed_auth_users()
    ident_clean = identifier.strip().lower()
    with get_db() as conn:
        row = conn.execute(
            "select * from auth_users where is_active = 1 and (lower(email) = ? or lower(user_id) = ?)",
            (ident_clean, ident_clean),
        ).fetchone()

    if not row:
        append_audit(ident_clean or "anonymous", "auth", "login", "auth_users", "DENY", "Unknown role account")
        raise PermissionError("Invalid work email or password.")

    candidate_hash = _hash_password(passcode, row["salt"])
    if not hmac.compare_digest(candidate_hash, row["password_hash"]):
        append_audit(row["user_id"], row["team_space"], "login", "auth_users", "DENY", "Invalid password")
        emit("audit", f"AUTH DENY: Failed sign-in attempt for {row['role']}")
        raise PermissionError("Invalid work email or password.")

    user_obj = {
        "user_id": row["user_id"],
        "handle": handle_for(row["email"], row["user_id"]),
        "email": row["email"],
        "name": row["role"],
        "role": row["role"],
        "team_space": row["team_space"],
        "team_space_label": row["team_space_label"],
        "primary_interface": row["primary_interface"],
        "entra_role": row["entra_role"],
        "waypoint_role": row["waypoint_role"],
        "groups": json.loads(row["groups_json"]),
        "can_approve_stages": json.loads(row["can_approve_stages_json"]),
        "is_primary_role": True,
    }
    from backend.core import tools
    tools.ensure_default_connections(user_obj["user_id"])
    token = issue_token(user_obj)
    append_audit(user_obj["user_id"], user_obj["team_space"], "login", "auth_users", "ALLOW", f"Signed in as {user_obj['role']}")
    emit("audit", f"Signed in: {user_obj['role']} ({user_obj['email']})")
    return {"ok": True, "token": token, "user": user_obj}
