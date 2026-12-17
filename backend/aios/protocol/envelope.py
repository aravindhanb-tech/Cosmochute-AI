"""The turn envelope: one structured shape for what a person (or an agent working for them) sends in a thread, and for
what comes back.

Request  {user_identity, author, thread_id, modalities[], target_language?, studio_artifact?, delegated_subtasks[], ...}
Response {..., envelope: {user_identity, thread_id, modalities_in, target_language, studio_artifact, delegated_subtasks,
                          pending_approval}}

Rules carried by the envelope:
  * voice is mic input only: a voice modality is a transcript (text). Audio bytes are refused on the way in, and no
    audio / speech field is ever sent back;
  * an agent may post into a person's thread only on behalf of that signed-in person, never under its own identity;
  * the envelope is never a source of document citations.
Legacy chat bodies ({user, message, attachments, input_mode}) are converted, so existing clients keep working.
"""

from __future__ import annotations

import base64
import re
from dataclasses import asdict, dataclass, field
from typing import Any

STUDIO_TYPES = ("web", "slides", "docs", "dashboard")
_LANG = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
_MAX_TEXT = 8000
_MAX_FILE = 25 * 1024 * 1024
_MAX_FILES = 8
_IMAGE_MIME = ("image/png", "image/jpeg", "image/gif", "image/webp")
_FILE_MIME = ("application/pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
              "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "text/plain", "text/csv", "text/markdown",
              "application/json", "model/step", "application/step", "application/octet-stream")
# never accepted, never returned: mic-only voice means a transcript in, text out
AUDIO_KEYS = ("audio", "audio_url", "tts", "speech", "speak", "voice_reply", "audio_base64", "ssml")
AUDIO_PAYLOAD = ("audio", "audio_url", "audio_base64")
_PATCH_OPS = ("add", "remove", "replace", "move")


class EnvelopeError(ValueError):
    """A request the protocol can't accept; the message is safe to show."""


@dataclass
class Modality:
    kind: str                       # text | voice_transcript | image | file
    text: str = ""
    name: str = ""
    mime: str = ""
    size: int = 0
    data: str = field(default="", repr=False)      # base64 payload for image/file (kept out of traces)


@dataclass
class StudioRef:
    type: str
    artifact_id: str = ""
    base_version: int = 0
    patch: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Envelope:
    user_identity: str              # the signed-in person's Entra audit id (never an email)
    actor_id: str                   # the app's user handle for that session
    thread_id: str
    author: dict[str, str]          # {"kind": "human"} or {"kind": "agent", "name": ..., "on_behalf_of": user_identity}
    modalities: list[Modality]
    target_language: str = ""
    studio_artifact: StudioRef | None = None
    delegated_subtasks: list[dict[str, Any]] = field(default_factory=list)
    pending_approval: dict[str, Any] | None = None
    tool_scope: str = "all"

    @property
    def text(self) -> str:
        return "\n".join(m.text for m in self.modalities if m.kind in ("text", "voice_transcript") and m.text).strip()

    @property
    def voice(self) -> bool:
        return any(m.kind == "voice_transcript" for m in self.modalities)

    @property
    def attachments(self) -> list[dict[str, Any]]:
        return [{"name": m.name, "mime": m.mime, "size": m.size, "data": m.data} for m in self.modalities if m.kind in ("image", "file")]

    def summary(self) -> dict[str, Any]:
        """What goes back to the client and into traces: no payload bytes."""
        return {"user_identity": self.user_identity, "thread_id": self.thread_id, "author": dict(self.author),
                "modalities_in": [m.kind for m in self.modalities], "target_language": self.target_language,
                "studio_artifact": asdict(self.studio_artifact) if self.studio_artifact else None,
                "delegated_subtasks": list(self.delegated_subtasks)}


def _b64_size(data: str) -> int:
    try:
        return len(base64.b64decode(data or "", validate=True))
    except Exception as e:
        raise EnvelopeError("An attached file couldn't be read.") from e


def _modality(raw: dict[str, Any]) -> Modality:
    if not isinstance(raw, dict):
        raise EnvelopeError("Each part of a message must be an object.")
    if any(k in raw for k in AUDIO_KEYS):
        raise EnvelopeError("Voice is sent as the microphone transcript only; audio isn't accepted.")
    kind = str(raw.get("kind") or raw.get("type") or "").strip()
    if kind in ("text", "voice_transcript"):
        text = str(raw.get("text") or "")
        if not text.strip():
            raise EnvelopeError("A text part is empty.")
        if len(text) > _MAX_TEXT:
            raise EnvelopeError(f"A message can be at most {_MAX_TEXT} characters.")
        return Modality(kind, text=text)
    if kind in ("image", "file"):
        name, mime, data = str(raw.get("name") or "").strip(), str(raw.get("mime") or "").strip().lower(), str(raw.get("data") or "")
        if not name or "/" in name or "\\" in name or name.startswith("."):
            raise EnvelopeError("An attached file needs a plain file name.")
        if mime.startswith("audio/") or mime.startswith("video/"):
            raise EnvelopeError("Voice is sent as the microphone transcript only; audio isn't accepted.")
        allowed = _IMAGE_MIME if kind == "image" else _FILE_MIME + _IMAGE_MIME
        if mime not in allowed:
            raise EnvelopeError(f"{name}: this file type isn't supported.")
        size = _b64_size(data)
        if size == 0 or size > _MAX_FILE:
            raise EnvelopeError(f"{name}: files must be between 1 byte and 25 MB.")
        return Modality(kind, name=name[:200], mime=mime, size=size, data=data)
    raise EnvelopeError(f"Unknown message part: {kind or 'missing kind'}.")


def _studio(raw: Any) -> StudioRef | None:
    if not raw:
        return None
    if not isinstance(raw, dict) or raw.get("type") not in STUDIO_TYPES:
        raise EnvelopeError("A Studio artifact must be one of: " + ", ".join(STUDIO_TYPES) + ".")
    aid = str(raw.get("artifact_id") or "")
    if aid and not re.fullmatch(r"ST-[0-9a-f]{16}", aid):
        raise EnvelopeError("Unknown Studio artifact.")
    patch = raw.get("patch") or []
    if not isinstance(patch, list) or len(patch) > 200:
        raise EnvelopeError("A Studio edit must be a list of at most 200 changes.")
    for op in patch:
        if not isinstance(op, dict) or op.get("op") not in _PATCH_OPS or not str(op.get("path", "")).startswith("/"):
            raise EnvelopeError("Each Studio change needs an op (add, remove, replace, move) and a path.")
    if patch and not aid:
        raise EnvelopeError("A Studio edit needs the artifact it changes.")
    return StudioRef(raw["type"], aid, int(raw.get("base_version") or 0), patch)


def parse(body: dict[str, Any], principal: Any) -> Envelope:
    """Validate a request body (envelope or legacy chat shape) for this signed-in person. Fail closed."""
    if principal is None or not getattr(principal, "audit_id", ""):
        raise EnvelopeError("Sign in to continue.")
    if not isinstance(body, dict):
        raise EnvelopeError("The request must be an object.")
    if any(body.get(k) for k in AUDIO_PAYLOAD):
        raise EnvelopeError("Voice is sent as the microphone transcript only; audio isn't accepted.")
    # a request for a spoken reply is simply never honoured (mic-only voice): the flag is dropped in to_chat_body
    claimed = str(body.get("user_identity") or "")
    if claimed and claimed != principal.audit_id:
        raise EnvelopeError("This message was sent for a different signed-in person.")
    author = body.get("author") or {"kind": "human"}
    if not isinstance(author, dict) or author.get("kind") not in ("human", "agent"):
        raise EnvelopeError("Unknown author.")
    if author["kind"] == "agent":
        if author.get("on_behalf_of") != principal.audit_id or not str(author.get("name") or "").strip():
            raise EnvelopeError("An agent can post here only for the signed-in person.")
        author = {"kind": "agent", "name": str(author["name"])[:60], "on_behalf_of": principal.audit_id}
    else:
        author = {"kind": "human"}
    if "modalities" in body:
        raw = body.get("modalities")
        if not isinstance(raw, list) or not raw:
            raise EnvelopeError("A message needs at least one part.")
        mods = [_modality(m) for m in raw]
    else:     # legacy chat body
        mods = []
        msg = str(body.get("message") or "")
        if msg.strip():
            mods.append(_modality({"kind": "voice_transcript" if body.get("input_mode") == "voice" else "text", "text": msg}))
        for a in body.get("attachments") or []:
            mime = str((a or {}).get("mime") or "").lower()
            mods.append(_modality({**(a or {}), "kind": "image" if mime in _IMAGE_MIME else "file"}))
    if not mods:
        raise EnvelopeError("A message needs at least one part.")
    if sum(1 for m in mods if m.kind in ("image", "file")) > _MAX_FILES:
        raise EnvelopeError(f"Attach at most {_MAX_FILES} files at a time.")
    if sum(1 for m in mods if m.kind == "voice_transcript") > 1:
        raise EnvelopeError("Send one voice transcript per message.")
    lang = str(body.get("target_language") or "").strip()
    if lang and not _LANG.match(lang):
        raise EnvelopeError("target_language must be a language code such as de or pt-BR.")
    subs = body.get("delegated_subtasks") or []
    if not isinstance(subs, list) or len(subs) > 20:
        raise EnvelopeError("delegated_subtasks must be a list of at most 20 items.")
    subs = [{"agent": str(s.get("agent") or "")[:40], "task": str(s.get("task") or "")[:300], "status": str(s.get("status") or "queued")[:20]}
            for s in subs if isinstance(s, dict) and s.get("agent")]
    thread = str(body.get("thread_id") or body.get("session_id") or "").strip()[:120]
    return Envelope(user_identity=principal.audit_id, actor_id=str(body.get("user") or ""), thread_id=thread, author=author,
                    modalities=mods, target_language=lang, studio_artifact=_studio(body.get("studio_artifact")),
                    delegated_subtasks=subs, tool_scope=str(body.get("tool_scope") or "all"))


def to_chat_body(env: Envelope, body: dict[str, Any]) -> dict[str, Any]:
    """The router's chat body for an envelope (the router keeps its existing contract)."""
    out = {k: v for k, v in body.items() if k not in ("modalities", "author", "user_identity") + AUDIO_KEYS}
    out.update(message=env.text, attachments=env.attachments, input_mode="voice" if env.voice else "text", tool_scope=env.tool_scope)
    if env.thread_id:
        out.setdefault("session_id", env.thread_id)
    return out


def _subtasks(res: dict[str, Any]) -> list[dict[str, Any]]:
    """Which sub-graph agents worked on this turn, from the kernel trace."""
    tr = res.get("agent_trace") or {}
    out = []
    k = tr.get("kernel") or {}
    if k.get("domain"):
        out.append({"agent": k["domain"], "task": k.get("reason", ""), "status": "done"})
    cm = tr.get("code_mode") or {}
    if cm:
        out.append({"agent": "code_mode", "task": f"{cm.get('calls', 0)} tool calls in one script", "status": cm.get("status", "")})
    return out


def _synthesize(res: dict[str, Any]) -> None:
    """Typed ui_blocks, the tool-run strip and document Sources, built deterministically from this turn's tool results."""
    calls = res.pop("_ui_calls", None) or []
    try:
        from backend.aios.response import synthesizer

        out = synthesizer.synthesize(res, calls)
        res["ui_blocks"] = [b.model_dump(mode="json") for b in out["ui_blocks"]]
        res["tool_run"] = out["tool_run"].model_dump(mode="json")
        res["document_sources"] = [d.model_dump(mode="json") for d in out["sources"]]
        if not str(res.get("answer") or "").strip() and out["answer_markdown"]:
            res["answer"] = out["answer_markdown"]
    except Exception:
        import logging

        logging.getLogger("cosmo.protocol").exception("could not build ui_blocks")
        res.setdefault("ui_blocks", [])
        res.setdefault("document_sources", [])


def respond(res: dict[str, Any], env: Envelope | None) -> dict[str, Any]:
    """Attach the response envelope. Strips any audio field; Sources stay exactly what the answer cited."""
    for k in AUDIO_KEYS:
        res.pop(k, None)
    _synthesize(res)
    act = res.get("os_action") or {}
    appr = act.get("approval") or {}
    pending = None
    if act.get("status") == "approval_required" and appr.get("approval_id"):
        pending = {"approval_id": appr["approval_id"], "tool": appr.get("tool") or act.get("tool", ""), "title": appr.get("title") or "",
                   "steps": ["Inspect Diff", "Approve & Commit"]}
    studio = res.get("studio_artifact")
    out = (env.summary() if env else {"modalities_in": [], "delegated_subtasks": []})
    out.update(pending_approval=pending, delegated_subtasks=(out.get("delegated_subtasks") or []) + _subtasks(res),
               studio_artifact={k: studio.get(k) for k in ("type", "artifact_id", "version", "title")} if isinstance(studio, dict) else
               out.get("studio_artifact"))
    if env and env.target_language:
        out["target_language"] = env.target_language
    res["envelope"] = out
    return res
