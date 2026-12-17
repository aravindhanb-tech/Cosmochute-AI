"""Host-side proxy for every tool call a Code Mode script makes.

The sandbox holds no credentials. Each call it emits lands here, on the host, where:
  * the tool must be one this script was given, and one the signed-in person can use (fail closed, with the missing
    permission named);
  * READ and DRAFT calls run through the normal permission layer with the person's own delegated access
    (Microsoft Entra, GitHub, GitLab, WayPoint) and their result goes back to the script, with anything that looks like
    a credential removed;
  * a WRITE call is only staged (a preview, nothing changes outside), the script is stopped, and the staged change is
    handed to the human review (interrupt) flow: Inspect Diff -> Approve & Commit, with its idempotency key.
Raw results stay in the sandbox and in this host-side record; only the script's condensed return and the documents
actually read go back to the model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

_SECRET_KEYS = re.compile(r"(?:^|_)(?:token|access_token|refresh_token|secret|password|passwd|api_key|apikey|authorization|cookie|"
                          r"client_secret|private_key|session)(?:$|_)", re.I)


class Halt(Exception):
    """A change was requested: the script stops here and the change waits for the person's review."""

    def __init__(self, staged: dict[str, Any]):
        super().__init__("change staged for review")
        self.staged = staged


def scrub(v: Any, depth: int = 0) -> Any:
    """Drop credential-looking keys and values from anything going into the sandbox."""
    from backend.aios.router import policy_classifier

    if depth > 12:
        return None
    if isinstance(v, dict):
        return {k: scrub(x, depth + 1) for k, x in v.items() if not _SECRET_KEYS.search(str(k))}
    if isinstance(v, (list, tuple)):
        return [scrub(x, depth + 1) for x in v]
    if isinstance(v, str):
        return policy_classifier._SECRETS.sub("[removed]", v)
    if isinstance(v, (int, float, bool)) or v is None:
        return v
    if hasattr(v, "__dataclass_fields__"):                       # e.g. Citation objects: plain fields only
        return scrub({k: getattr(v, k) for k in v.__dataclass_fields__}, depth + 1)
    return str(v)


def _missing(tool: str) -> str:
    from backend.aios import gate

    t = gate.REGISTRY.get(tool)
    src = (t.source if t else "").lower()
    app = {"teams": "Microsoft Teams", "calendar": "Microsoft Calendar", "sharepoint": "SharePoint / OneDrive", "github": "GitHub",
           "gitlab": "GitLab", "waypoint": "WayPoint"}.get(src, src or "this app")
    return f"Not available with your current sign-in: {app} ({tool})."


@dataclass
class CredentialProxy:
    actor_id: str
    principal: Any
    allowed: set[str]
    provenance: str | Callable[[str], str] = "model"     # per tool: changes need the person's own request
    calls: list[dict[str, Any]] = field(default_factory=list)       # host-side record: tool, args, full gate output
    staged: dict[str, Any] | None = None
    denied: list[str] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)     # tool / API failures the script saw
    _seq: int = 0

    def handle(self, tool: str, args: Any) -> Any:
        """Run one script call. Returns the value for the script, raises Halt for a change, ValueError when refused."""
        from backend.aios import observability as obs

        with obs.span("codemode.tool_call", obs.TOOL, tool__name=tool, **{k.replace(".", "__"): v for k, v in obs.args_digest(args).items()}):
            return self._handle(tool, args)

    def _handle(self, tool: str, args: Any) -> Any:
        from backend.aios import capabilities, gate

        if self.staged is not None:
            raise ValueError("This script already stopped for a change that needs approval.")
        args = dict(args) if isinstance(args, dict) else {}
        if tool not in self.allowed:
            self.denied.append(tool)
            raise ValueError(f"{tool} isn't available to this script.")
        # whether this person may call it at all is decided by policy inside gate.invoke (Cedar + relationships)
        self._seq += 1
        seq = self._seq
        try:
            prov = self.provenance(tool) if callable(self.provenance) else self.provenance
            out = gate.invoke(self.actor_id, tool, args, provenance=prov, principal=self.principal)
        except gate.GateDenied as e:
            self.denied.append(tool)
            raise ValueError(str(e)) from None
        except Exception as e:                  # a tool / API failure the script may recover from
            self.failures.append({"seq": seq, "tool": tool, "args": args, "error_class": type(e).__name__})
            raise ValueError(f"{tool} failed: {type(e).__name__}") from None
        if out.get("not_connected"):            # refused by policy before anything ran: not a call, not a failure
            self.denied.append(tool)
            raise ValueError(out.get("skipped") or _missing(tool))
        self.calls.append({"tool": tool, "args": args, "out": out, "seq": seq})
        status = out.get("status")
        if status == "approval_required":
            self.staged = out
            raise Halt(out)
        if status == "skipped":
            self.failures.append({"seq": seq, "tool": tool, "args": args, "error_class": "Skipped"})
            raise ValueError(out.get("skipped") or f"{tool} was skipped.")
        if status == "blocked":
            appr = out.get("approval") or {}
            raise ValueError(f"This can't go ahead: {appr.get('blocked') or (out.get('result') or {}).get('blocked') or 'blocked'}")
        return scrub(out.get("result"))

    def os_action(self) -> dict[str, Any] | None:
        out = self.staged
        if not out:
            return None
        return {"tool": out["tool"], "tier": out["tier"], "principal": out.get("principal", ""), "status": out["status"],
                "summary": (out.get("approval") or {}).get("title") or out["tool"], "approval": out.get("approval"), "draft": None}
