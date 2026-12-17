"""Where things live. Nothing secret is written here: the session is in the OS keyring (see auth.py)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import typer

DEFAULT_API = "http://127.0.0.1:8010"


def app_dir() -> Path:
    d = Path(os.environ.get("COSMO_CLI_HOME") or typer.get_app_dir("cosmo"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _state_path() -> Path:
    return app_dir() / "state.json"


def load_state() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(**updates: object) -> None:
    s = {**load_state(), **updates}
    s = {k: v for k, v in s.items() if v not in (None, "")}
    _state_path().write_text(json.dumps(s, indent=2), encoding="utf-8")


def api_url(override: str | None = None) -> str:
    """--api, then COSMO_API_URL, then the saved choice, then the local backend."""
    return (override or os.environ.get("COSMO_API_URL") or load_state().get("api_url") or DEFAULT_API).rstrip("/")


def keyring_service() -> str:
    return os.environ.get("COSMO_KEYRING_SERVICE", "cosmo-cli")


def login_port() -> int:
    """The loopback port Microsoft sign-in returns to. The backend must allowlist http://127.0.0.1:<port>."""
    return int(os.environ.get("COSMO_CLI_LOGIN_PORT", "47615"))
