"""A typed-enough HTTP client for the Cosmo backend (same endpoints and contract as @cosmo/sdk)."""

from __future__ import annotations

import json
import random
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx

from cosmo_cli import auth

STREAM_EVENTS = ("workflow_alert", "approval_pending", "approval_committed", "turn_progress")


class CosmoError(Exception):
    """A message from Cosmo, written for people."""

    def __init__(self, message: str, status: int = 0, session_ended: bool = False):
        super().__init__(message)
        self.status, self.session_ended = status, session_ended


class Client:
    def __init__(self, api: str, session: auth.Session | None, timeout: float = 120.0):
        self.api, self.session = api.rstrip("/"), session
        self.http = httpx.Client(base_url=self.api, timeout=timeout, follow_redirects=False)

    def close(self) -> None:
        self.http.close()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.session.token}"} if self.session else {}

    def _call(self, method: str, path: str, body: dict | None = None) -> Any:
        try:
            r = self.http.request(method, path, json=body, headers=self._headers())
        except httpx.HTTPError as e:
            raise CosmoError(f"Cosmo can't be reached at {self.api}. Is the backend running?") from e
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400:
            msg = str((data or {}).get("error") or f"Cosmo returned {r.status_code}.") if isinstance(data, dict) else f"Cosmo returned {r.status_code}."
            # the session ended only if a request that carried it was refused for sign-in reasons (never on the exchange)
            ended = self.session is not None and path != "/api/auth/microsoft/exchange" and r.status_code in (401, 403) and any(w in msg.lower() for w in ("sign", "auth", "session", "token", "bearer"))
            if ended:
                auth.clear()
            raise CosmoError(msg + (" Run `cosmo login`." if ended else ""), r.status_code, ended)
        return data

    # ------------------------------------------------------------ sign-in

    def exchange(self, ms_code: str) -> auth.Session:
        current, self.session = self.session, None    # the exchange is unauthenticated
        try:
            d = self._call("POST", "/api/auth/microsoft/exchange", {"ms_code": ms_code})
        finally:
            self.session = current
        token = str(d.get("token") or "")
        if not token:
            raise CosmoError("Microsoft sign-in could not be completed. Run `cosmo login` again.")
        s = auth.Session(token, auth.token_expiry(token), dict(d.get("user") or {}))
        self.session = s
        return s

    def sign_out(self) -> None:
        if self.session:
            try:
                self._call("POST", "/api/auth/microsoft/signout", {})
            except CosmoError:
                pass

    # ------------------------------------------------------------ turns

    def turn(self, message: str, thread_id: str | None = None, scope: str = "all") -> dict:
        message = (message or "").strip()
        if not message:
            raise CosmoError("Type something to ask.")
        body: dict[str, Any] = {"message": message, "tool_scope": scope, "input_mode": "text"}
        if thread_id:
            body["thread_id"] = thread_id
        return self._call("POST", "/api/turn", body)

    # ------------------------------------------------------------ approvals

    def approvals(self) -> list[dict]:
        rows = self._call("GET", "/api/aios/approvals")
        return rows if isinstance(rows, list) else []

    def inspect(self, approval_id: str) -> dict:
        """Step 1, Inspect Diff. Only call after the change is shown to the person (the CLI prints it)."""
        return self._call("POST", "/api/aios/approvals/inspect",
                          {"approval_id": approval_id, "confirmed_on_screen": True, "via": "review_card"})

    def commit(self, approval_id: str, idem_key: str, diff_hash: str, retries: int = 3) -> dict:
        """Step 2, Approve & Commit. Idempotent: retrying with the same key never makes the change twice."""
        body = {"approval_id": approval_id, "idem_key": idem_key, "diff_hash": diff_hash,
                "confirmed_on_screen": True, "via": "review_card"}
        for i in range(retries + 1):
            try:
                return self._call("POST", "/api/aios/approvals/approve", body)
            except CosmoError as e:
                if e.status not in (0, 502, 503, 504) or i == retries:
                    raise
                time.sleep(0.25 * 2 ** i)
        raise AssertionError("unreachable")

    def dismiss(self, approval_id: str) -> dict:
        return self._call("POST", "/api/aios/approvals/reject", {"approval_id": approval_id})

    # ------------------------------------------------------------ live stream

    def stream(self, stop: threading.Event, last_event_id: str | None = None, alerts: bool = True,
               min_delay: float = 1.0, max_delay: float = 30.0) -> Iterator[dict]:
        """Live events, reconnecting with backoff and resuming from the last event id. Ends when `stop` is set."""
        delay = min_delay
        while not stop.is_set():
            headers = {**self._headers(), "Accept": "text/event-stream"}
            if last_event_id:
                headers["Last-Event-ID"] = last_event_id
            try:
                with self.http.stream("GET", "/api/stream" + ("" if alerts else "?alerts=0"), headers=headers,
                                      timeout=httpx.Timeout(10.0, read=60.0)) as r:
                    if r.status_code in (401, 403):
                        raise CosmoError("Live updates need you to sign in: run `cosmo login`.", r.status_code, True)
                    r.raise_for_status()
                    delay = min_delay
                    event, data = "", []
                    for line in r.iter_lines():
                        if stop.is_set():
                            return
                        if line == "":
                            if data and event in STREAM_EVENTS:
                                try:
                                    yield json.loads("\n".join(data))
                                except ValueError:
                                    pass
                            event, data = "", []
                        elif line.startswith(":"):
                            continue
                        else:
                            field, _, value = line.partition(":")
                            value = value[1:] if value.startswith(" ") else value
                            if field == "event":
                                event = value
                            elif field == "data":
                                data.append(value)
                            elif field == "id":
                                last_event_id = value
            except CosmoError:
                raise
            except httpx.HTTPError:
                pass
            stop.wait(min(max_delay, delay) * (0.8 + random.random() * 0.4))
            delay = min(max_delay, delay * 2)
