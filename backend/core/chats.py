"""Persistent per-user Chat History (create, list, update messages, rename, pin, delete, clear by time range)."""
from datetime import datetime, timedelta
import json
import uuid
from typing import Any

from backend.core.store import get_db, now


def list_sessions(user_id: str) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "select * from chat_sessions where user_id = ? order by pinned desc, updated_at desc, rowid desc",
            (user_id,),
        ).fetchall()
    return [
        {
            "session_id": r["session_id"],
            "user_id": r["user_id"],
            "title": r["title"],
            "pinned": bool(r["pinned"]),
            "messages": json.loads(r["messages_json"]),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]


def create_session(user_id: str, title: str = "New chat", messages: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    sid = f"chat-{uuid.uuid4().hex[:10]}"
    ts = now()
    msgs = messages or []
    with get_db() as conn:
        conn.execute(
            """insert into chat_sessions (session_id, user_id, title, pinned, messages_json, created_at, updated_at)
               values (?, ?, ?, 0, ?, ?, ?)""",
            (sid, user_id, title.strip() or "New chat", json.dumps(msgs), ts, ts),
        )
        conn.commit()
    return {
        "session_id": sid,
        "user_id": user_id,
        "title": title.strip() or "New chat",
        "pinned": False,
        "messages": msgs,
        "created_at": ts,
        "updated_at": ts,
    }


def update_session(
    user_id: str,
    session_id: str,
    title: str | None = None,
    pinned: bool | None = None,
    messages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    with get_db() as conn:
        row = conn.execute(
            "select * from chat_sessions where session_id = ? and user_id = ?",
            (session_id, user_id),
        ).fetchone()
        if not row:
            raise ValueError("Chat session not found")
        new_title = title.strip() if title is not None and title.strip() else row["title"]
        new_pinned = (1 if pinned else 0) if pinned is not None else row["pinned"]
        new_msgs = json.dumps(messages) if messages is not None else row["messages_json"]
        ts = now()
        conn.execute(
            "update chat_sessions set title = ?, pinned = ?, messages_json = ?, updated_at = ? where session_id = ? and user_id = ?",
            (new_title, new_pinned, new_msgs, ts, session_id, user_id),
        )
        conn.commit()
    return {
        "session_id": session_id,
        "user_id": user_id,
        "title": new_title,
        "pinned": bool(new_pinned),
        "messages": json.loads(new_msgs),
        "created_at": row["created_at"],
        "updated_at": ts,
    }


def delete_session(user_id: str, session_id: str) -> dict[str, Any]:
    with get_db() as conn:
        conn.execute("delete from chat_sessions where session_id = ? and user_id = ?", (session_id, user_id))
        conn.commit()
    return {"ok": True, "session_id": session_id}


def clear_sessions(user_id: str, range_key: str = "all") -> dict[str, Any]:
    rk = (range_key or "all").strip().lower()
    deltas = {
        "1h": timedelta(hours=1),
        "24h": timedelta(hours=24),
        "today": timedelta(hours=24),
        "7d": timedelta(days=7),
        "30d": timedelta(days=30),
    }
    with get_db() as conn:
        if rk in deltas:
            cutoff = (datetime.now() - deltas[rk]).strftime("%Y-%m-%d %H:%M:%S")
            cur = conn.execute(
                "delete from chat_sessions where user_id = ? and updated_at >= ?",
                (user_id, cutoff),
            )
        else:
            cur = conn.execute("delete from chat_sessions where user_id = ?", (user_id,))
        conn.commit()
    return {"ok": True, "cleared": True, "range": rk, "deleted": cur.rowcount}
