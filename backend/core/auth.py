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
        cols = {r["name"] for r in conn.execute("pragma table_info(auth_users)").fetchall()}
        if "display_name" not in cols:
            conn.execute("alter table auth_users add column display_name text")
        for u in users():
            if not u.get("is_primary_role", False):
                continue
            uid = u["user_id"]
            primary_ids.add(uid)
            email = u.get("email", f"{uid}@cosmochute.com").lower()
            existing = conn.execute("select user_id from auth_users where user_id = ?", (uid,)).fetchone()
            if existing:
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

    display = row["display_name"] if ("display_name" in row.keys() and row["display_name"]) else row["role"]
    user_obj = {
        "user_id": row["user_id"],
        "handle": handle_for(row["email"], row["user_id"]),
        "email": row["email"],
        "name": display,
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


def update_profile(
    user_id: str,
    display_name: str | None = None,
    new_email: str | None = None,
    current_password: str | None = None,
    new_password: str | None = None,
) -> dict[str, Any]:
    """Update signed-in user's display name, email, and/or password cleanly in `auth_users`."""
    seed_auth_users()
    with get_db() as conn:
        row = conn.execute("select * from auth_users where user_id = ? and is_active = 1", (user_id,)).fetchone()
        if not row:
            raise PermissionError("User account not found.")

        next_email = row["email"]
        if new_email is not None and new_email.strip():
            cand_email = new_email.strip().lower()
            if "@" not in cand_email:
                raise ValueError("Please enter a valid work email address.")
            conflict = conn.execute(
                "select user_id from auth_users where lower(email) = ? and user_id != ?",
                (cand_email, user_id),
            ).fetchone()
            if conflict:
                raise ValueError("That email is already assigned to another account.")
            next_email = cand_email

        next_name = row["display_name"] if ("display_name" in row.keys() and row["display_name"]) else row["role"]
        if display_name is not None and display_name.strip():
            next_name = display_name.strip()

        next_hash = row["password_hash"]
        next_salt = row["salt"]
        if new_password:
            if not current_password:
                raise PermissionError("Enter your current password to set a new password.")
            if not hmac.compare_digest(_hash_password(current_password, row["salt"]), row["password_hash"]):
                raise PermissionError("Current password is incorrect.")
            if len(new_password.strip()) < 4:
                raise ValueError("New password must be at least 4 characters.")
            next_salt = secrets.token_hex(16)
            next_hash = _hash_password(new_password.strip(), next_salt)

        conn.execute(
            "update auth_users set email = ?, display_name = ?, password_hash = ?, salt = ? where user_id = ?",
            (next_email, next_name, next_hash, next_salt, user_id),
        )
        conn.commit()
        updated = conn.execute("select * from auth_users where user_id = ?", (user_id,)).fetchone()

    user_obj = {
        "user_id": updated["user_id"],
        "handle": handle_for(updated["email"], updated["user_id"]),
        "email": updated["email"],
        "name": updated["display_name"] or updated["role"],
        "role": updated["role"],
        "team_space": updated["team_space"],
        "team_space_label": updated["team_space_label"],
        "primary_interface": updated["primary_interface"],
        "entra_role": updated["entra_role"],
        "waypoint_role": updated["waypoint_role"],
        "groups": json.loads(updated["groups_json"]),
        "can_approve_stages": json.loads(updated["can_approve_stages_json"]),
        "is_primary_role": True,
    }
    token = issue_token(user_obj)
    append_audit(user_id, user_obj["team_space"], "update_profile", "auth_users", "ALLOW", f"Updated profile ({next_email})")
    return {"ok": True, "token": token, "user": user_obj}
