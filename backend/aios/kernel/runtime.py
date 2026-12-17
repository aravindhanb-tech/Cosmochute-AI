"""Per-turn handles the graph nodes need but that must never be checkpointed (callables, the live session dict)."""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

_TURN: ContextVar[dict[str, Any] | None] = ContextVar("cosmo_kernel_turn", default=None)


def bind(turn: dict[str, Any]) -> Any:
    return _TURN.set(turn)


def release(token: Any) -> None:
    _TURN.reset(token)


def current() -> dict[str, Any]:
    t = _TURN.get()
    if t is None:
        raise RuntimeError("kernel node ran outside a chat turn")
    return t
