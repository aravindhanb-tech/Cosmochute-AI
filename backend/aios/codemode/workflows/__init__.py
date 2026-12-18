"""Pre-compiled Code Mode workflows: fixed, reviewed scripts for the operational scenarios, run with no model.

Each workflow is a typed script run in the Code Mode sandbox. Every tool call it makes goes to the host credential
proxy, which runs it through the same policy check as any other call (Cedar + relationships) with the person's own
delegated sign-in; the script never sees a token. When the sandbox runtime (Node) isn't installed, the same steps run
on the host through the same proxy, so the result and the checks are identical. The joins happen on the host, from the
proxy's full record, never from what the script condensed.

  daily_ops_digest   today's meetings with full details, pending approvals, failing GitLab merge requests and the
                     WayPoint items they block (Scenario 1: the morning brief)
  spec_change_impact_check   a spec changed: which requirement statements, which open merge requests; stages a
                     comment on each for review (Scenario 2)
  thread_to_tracked_work     a Teams message becomes a GitLab issue linked to WayPoint, staged for review (Scenario 3)
  gitlab_mr_ci_triage        a pipeline failed: failed jobs, blocked WayPoint items, the author, a shared free slot;
                     stages a fix-up Teams meeting for review (Scenario 4)

The event-driven ones run on the host through the credential proxy (same policy, same delegated sign-in).
"""

from __future__ import annotations

from typing import Any, Callable

from backend.aios.codemode.workflows import (daily_ops_digest, gitlab_mr_ci_triage, spec_change_impact_check,
                                             thread_to_tracked_work)

REGISTRY: dict[str, Callable[..., dict[str, Any]]] = {
    "daily_ops_digest": daily_ops_digest.run,
    "spec_change_impact_check": spec_change_impact_check.run,
    "thread_to_tracked_work": thread_to_tracked_work.run,
    "gitlab_mr_ci_triage": gitlab_mr_ci_triage.run,
}


def run(name: str, actor_id: str, principal: Any, args: dict[str, Any] | None = None) -> dict[str, Any]:
    fn = REGISTRY.get(name)
    if fn is None:
        raise KeyError(f"No workflow called {name!r}.")
    return fn(actor_id, principal, dict(args or {}))
