"""Shared by the event-driven workflows: read through the credential proxy, stage a change for review, tell the person.

Reads: every call goes through CredentialProxy -> gate.invoke (Cedar + relationship check, the person's own delegated
sign-in); an app that isn't connected returns None and is named, never a crash.
Changes: staged with provenance "workflow" (allowed only for gate.WORKFLOW_STAGEABLE tools), paused at the review
thread's interrupt(), announced as approval_pending on the person's own stream with a Teams card whose only action is
Inspect Diff. Nothing is committed here: Approve & Commit (idempotency key + diff hash) is the person's.
"""

from __future__ import annotations

import datetime as dt
from typing import Any


class Reader:
    def __init__(self, actor_id: str, principal: Any):
        from backend.aios import capabilities, untrusted
        from backend.aios.codemode.mcp_credential_proxy import CredentialProxy

        self.actor_id, self.principal = actor_id, principal
        self.usable = capabilities.usable_tools(principal)
        self.proxy = CredentialProxy(actor_id, principal, set(self.usable), untrusted.MODEL)
        self.skipped: list[str] = []

    def __call__(self, tool: str, args: dict[str, Any] | None = None) -> Any:
        if tool not in self.usable:
            self.skipped.append(tool)
            return None
        try:
            return self.proxy.handle(tool, dict(args or {}))
        except Exception:
            self.skipped.append(tool)
            return None

    def raw(self, tool: str) -> list[dict[str, Any]]:
        """Full results the proxy recorded (the joins use these, not what a script condensed)."""
        from backend.aios.codemode.mcp_credential_proxy import scrub

        return [scrub((c.get("out") or {}).get("result")) for c in self.proxy.calls if c["tool"] == tool]

    def steps(self) -> list[dict[str, Any]]:
        return [{"tool": c["tool"], "args": c.get("args") or {}} for c in self.proxy.calls]


def stage(actor_id: str, principal: Any, tool: str, args: dict[str, Any], thread: str = "") -> dict[str, Any]:
    """Stage one change for this person's review. Returns {approval, teams_card, event} or {not_staged: why}."""
    from backend.aios import gate, untrusted
    from backend.aios.protocol import events, teams_cards

    try:
        out = gate.invoke(actor_id, tool, args, provenance=untrusted.WORKFLOW, principal=principal)
    except gate.GateDenied as e:
        return {"not_staged": str(e)}
    except Exception as e:
        return {"not_staged": f"{tool} couldn't be prepared ({type(e).__name__})."}
    if out.get("not_connected"):
        return {"not_staged": str(out.get("skipped") or f"{tool} isn't connected for you.")}
    appr = out.get("approval") or {}
    if out.get("status") == "blocked":
        return {"not_staged": str(appr.get("blocked") or "blocked"), "approval": appr}
    if out.get("status") == "already_committed":
        res = appr.get("result") or {}
        return {"not_staged": "This was already done" + (f": {res['url']}" if str(res.get("url") or "").startswith("https://") else "."),
                "already_done": True, "approval": appr}
    if out.get("status") != "approval_required" or not appr.get("approval_id"):
        return {"not_staged": f"{tool} returned {out.get('status')}"}
    try:
        from backend.aios import kernel

        if kernel.enabled():
            from backend.aios.kernel import review

            review.open_review(actor_id, {**out, "tool": tool})
    except Exception:
        pass                                       # the approval row still holds the two-step check
    ev = events.publish(actor_id, {"event": "approval_pending", "approval_id": appr["approval_id"], "title": appr.get("title") or tool,
                                   "tool": tool, "thread_id": thread})
    card = teams_cards.approval_card(appr, str(getattr(principal, "oid", "") or ""), stage="review")
    return {"approval": appr, "teams_card": card, "event": ev, "deduplicated": bool(out.get("deduplicated"))}


def alert(actor_id: str, key: str, app: str, title: str, detail: str, urgent: bool = False) -> dict[str, Any]:
    from backend.aios.protocol import events

    return events.publish(actor_id, {"event": "workflow_alert", "id": key, "app": app, "title": title[:200], "detail": detail[:400],
                                     "url": "/", "urgent": urgent, "at": dt.datetime.now(dt.timezone.utc).isoformat()})


def for_each_signed_in(fn: Any) -> list[dict[str, Any]]:
    """Run fn(actor_id, principal) under each live sign-in's own session; one failure never stops the others."""
    from backend.aios import identity
    from backend.connectors import ms_oauth

    out = []
    for s in ms_oauth.active_sessions():
        tok = ms_oauth.bind_session(s["msid"])
        try:
            principal = identity.resolve_principal(s["actor_id"])
            out.append({"actor": s["actor_id"], **(fn(s["actor_id"], principal) or {})})
        except Exception as e:
            out.append({"actor": s["actor_id"], "status": "skipped", "error_class": type(e).__name__})
        finally:
            ms_oauth.unbind(tok)
    return out
