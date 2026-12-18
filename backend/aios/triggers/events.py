"""Event triggers: an outside event starts a workflow for the people it concerns, under each person's own sign-in.

  gitlab(headers, payload)     POST /webhooks/gitlab: a Pipeline Hook with status failed -> gitlab_mr_ci_triage
                               (secret checked in constant time; each delivery handled once, by X-Gitlab-Event-UUID)
  m365(results)                POST /webhooks/m365: a SharePoint / OneDrive change (clientState and the validationToken
                               handshake are checked by the Graph webhook handler) -> spec_change_impact_check
  teams_message_action(...)    POST /api/teams/message-action: "Track this" on a Teams message -> thread_to_tracked_work,
                               for the one person Teams verified, never anyone else

Work runs off the request thread so the sender gets its 200 at once. Who it runs for is always a live sign-in; nothing
in an event can make Cosmo act as someone. Changes are only ever staged for review.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Callable

log = logging.getLogger("cosmo.triggers")
_SEEN: "OrderedDict[str, float]" = OrderedDict()
_LOCK = threading.Lock()
SYNC = False                                  # tests run triggers inline


def seen_before(delivery: str, keep: int = 5000) -> bool:
    """True when this delivery id was already handled (webhook retries are dropped)."""
    if not delivery:
        return False
    with _LOCK:
        if delivery in _SEEN:
            return True
        _SEEN[delivery] = time.time()
        while len(_SEEN) > keep:
            _SEEN.popitem(last=False)
    return False


def _spawn(fn: Callable[[], Any]) -> list[Any]:
    if SYNC:
        return fn()
    threading.Thread(target=lambda: _safe(fn), name="cosmo-trigger", daemon=True).start()
    return []


def _safe(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Exception as e:
        log.warning("trigger failed (%s)", type(e).__name__)
        return []


def gitlab(headers: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Called after the webhook secret was verified. Starts CI triage for a failed pipeline."""
    from backend.aios.codemode import workflows
    from backend.aios.codemode.workflows._common import for_each_signed_in

    h = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
    delivery = str(h.get("x-gitlab-event-uuid") or h.get("x-gitlab-webhook-uuid") or "")
    if seen_before(f"gitlab:{delivery}"):
        return {"deduplicated": True}
    attrs = payload.get("object_attributes") or {}
    if payload.get("object_kind") != "pipeline" or str(attrs.get("status")) != "failed":
        return {"triage": False}
    mr = (payload.get("merge_request") or {}).get("iid")
    args = {"pipeline_id": int(attrs.get("id") or 0), "ref": str(attrs.get("ref") or ""), "mr": int(mr or 0),
            "author_name": str((payload.get("user") or {}).get("name") or ""), "stage_invite": True, "notify": True}
    runs = _spawn(lambda: for_each_signed_in(lambda a, p: workflows.run("gitlab_mr_ci_triage", a, p, args)))
    return {"triage": True, "pipeline_id": args["pipeline_id"], "runs": len(runs) if isinstance(runs, list) else 0}


_ITEM = re.compile(r"drives/([^/]+)/items/([^/?]+)", re.I)


def m365(results: list[dict[str, Any]], window_s: int = 900) -> dict[str, Any]:
    """New (not deduplicated) Graph change notifications -> the spec check for each changed document, per person."""
    from backend.aios.codemode import workflows
    from backend.aios.codemode.workflows._common import for_each_signed_in

    fresh = [r for r in results if not r.get("deduplicated") and r.get("resource")]
    if not fresh:
        return {"checked": 0}
    cites = [f"m365:{m.group(1)}:{m.group(2)}" for r in fresh for m in [_ITEM.search(str(r["resource"]))] if m]

    def one(actor: str, principal: Any) -> dict[str, Any]:
        targets = list(cites)
        if not targets:                        # a drive-level notification: the person's recently changed documents
            from backend.connectors import m365_client

            cutoff = time.time() - window_s
            for f in m365_client.recent_files(actor, 20):
                ts = _ts(f.get("modified"))
                if ts >= cutoff and re.search(r"\.(?:pdf|docx?|md|txt)$", str(f.get("name") or ""), re.I) and f.get("drive_id"):
                    targets.append(f"m365:{f['drive_id']}:{f['id']}")
        res = [workflows.run("spec_change_impact_check", actor, principal, {"cite": c, "stage_comments": True, "notify": True})
               for c in dict.fromkeys(targets)][:5]
        return {"documents": len(res), "affected": sum(len(r.get("affected") or []) for r in res)}

    runs = _spawn(lambda: for_each_signed_in(one))
    return {"checked": len(fresh), "runs": len(runs) if isinstance(runs, list) else 0}


def _ts(v: Any) -> float:
    import datetime as dt

    try:
        return dt.datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def teams_message_action(activity: dict[str, Any], verified_oid: str) -> dict[str, Any]:
    """A message-extension action ("Track this"). Runs only for the signed-in person Teams verified."""
    from backend.aios import identity
    from backend.aios.codemode import workflows
    from backend.connectors import ms_oauth

    caller = str(((activity.get("from") or {}).get("aadObjectId")) or "")
    if not verified_oid or caller != verified_oid:
        return _task_message("This action couldn't be verified.")
    value = activity.get("value") or {}
    msg = value.get("messagePayload") or {}
    if not msg:
        return _task_message("Choose “Track this” on a Teams message.")
    for s in ms_oauth.active_sessions():
        tok = ms_oauth.bind_session(s["msid"])
        try:
            principal = identity.resolve_principal(s["actor_id"])
            if str(getattr(principal, "oid", "")) != verified_oid:
                continue
            out = workflows.run("thread_to_tracked_work", s["actor_id"], principal,
                                {"message": msg, "title": str((value.get("data") or {}).get("title") or ""), "notify": True})
        except Exception as e:
            log.warning("message action failed (%s)", type(e).__name__)
            return _task_message("I couldn't prepare that issue. Try again from Cosmo.")
        finally:
            ms_oauth.unbind(tok)
        issue = out.get("issue") or {}
        if issue.get("teams_card"):
            return {"composeExtension": {"type": "result", "attachmentLayout": "list",
                                         "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive",
                                                          "content": issue["teams_card"]}]}, "workflow": out}
        return _task_message(issue.get("not_staged") or "Nothing to track in that message.")
    return _task_message("Sign in to Cosmo first, then try again.")


def _task_message(text: str) -> dict[str, Any]:
    return {"task": {"type": "message", "value": text}}
