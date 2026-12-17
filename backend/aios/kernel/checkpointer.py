"""Where kernel checkpoints live.

  * AURORA_PG_DSN / COSMO_CHECKPOINT_DSN set to a postgres:// DSN: LangGraph's PostgresSaver (Aurora PostgreSQL with
    pgvector works; the saver only needs plain tables).
  * otherwise: a local SQLite file under state/ (no server, no Docker needed).
  * COSMO_CHECKPOINT=memory: in-process only (tests).
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from typing import Any

from backend.core.config import load_env

_LOCK = threading.Lock()
_SAVER: Any = None
_KIND = ""
_PG_CM: Any = None


def dsn() -> str:
    load_env()
    for k in ("COSMO_CHECKPOINT_DSN", "AURORA_PG_DSN"):
        v = (os.environ.get(k) or "").strip()
        if v.startswith(("postgres://", "postgresql://")):
            return v
    return ""


def get() -> Any:
    """The process-wide checkpointer (created once)."""
    global _SAVER, _KIND, _PG_CM
    with _LOCK:
        if _SAVER is not None:
            return _SAVER
        mode = (os.environ.get("COSMO_CHECKPOINT") or "").strip().lower()
        if mode == "memory":
            from langgraph.checkpoint.memory import InMemorySaver

            _SAVER, _KIND = InMemorySaver(), "memory"
            return _SAVER
        url = dsn()
        if url:
            try:
                from langgraph.checkpoint.postgres import PostgresSaver

                _PG_CM = PostgresSaver.from_conn_string(url)
                saver = _PG_CM.__enter__()
                saver.setup()
                _SAVER, _KIND = saver, "postgres"
                return _SAVER
            except Exception as e:   # the database is down or unreachable: keep working locally, say why in the log
                logging.getLogger("cosmo.kernel").warning("Postgres checkpoints unavailable, using local SQLite: %s",
                                                          type(e).__name__)
        from langgraph.checkpoint.sqlite import SqliteSaver

        from backend.core import store

        folder = store.STATE_DIR          # follows the app's state folder (tests point it at a throw-away one)
        folder.mkdir(parents=True, exist_ok=True)
        _SAVER = SqliteSaver(sqlite3.connect(str(folder / "kernel_checkpoints.db"), check_same_thread=False))
        _KIND = "sqlite"
        return _SAVER


def kind() -> str:
    get()
    return _KIND


def reset() -> None:
    """Tests: drop the cached saver."""
    global _SAVER, _KIND, _PG_CM
    with _LOCK:
        if _PG_CM is not None:
            try:
                _PG_CM.__exit__(None, None, None)
            except Exception:
                pass
        _SAVER, _KIND, _PG_CM = None, "", None
