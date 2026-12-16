"""Speech-to-text adapters for the chat bar's mic (voice input only: Cosmo never speaks answers aloud).
Private by default: a local model or our own private endpoint; when none is configured the browser's
Web Speech API transcribes (local development).

  COSMO_STT_PROVIDER  faster_whisper | openai | browser (default)
      faster_whisper: local model COSMO_STT_MODEL (default base.en), CPU/GPU via COSMO_STT_DEVICE
      openai:         a private OpenAI-compatible server (e.g. a self-hosted Whisper) at COSMO_STT_ENDPOINT (.../v1)
  COSMO_SPEECH_API_KEY optional bearer for the private endpoints
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import time
import urllib.request
import uuid
from typing import Any

MAX_AUDIO_BYTES = 10 * 1024 * 1024
_WHISPER: dict[str, Any] = {}


class VoiceUnavailable(RuntimeError):
    pass


def _env(key: str, default: str = "") -> str:
    from backend.core.config import load_env

    load_env()
    return os.environ.get(key, default).strip()


def config() -> dict[str, Any]:
    stt = _env("COSMO_STT_PROVIDER", "browser").lower()
    return {"stt": stt if stt in ("faster_whisper", "openai") else "browser"}


def _auth() -> dict[str, str]:
    key = _env("COSMO_SPEECH_API_KEY")
    return {"authorization": f"Bearer {key}"} if key else {}


def transcribe(audio_b64: str, mime: str = "audio/webm") -> dict[str, Any]:
    prov = config()["stt"]
    if prov == "browser":
        raise VoiceUnavailable("No server speech recognition is configured; the browser recognises speech instead.")
    audio = base64.b64decode(audio_b64 or "", validate=False)
    if not audio or len(audio) > MAX_AUDIO_BYTES:
        raise ValueError("Audio is empty or too long.")
    t0 = time.perf_counter()
    ext = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/mpeg": ".mp3",
           "audio/mp4": ".m4a"}.get((mime or "").split(";")[0], ".webm")
    if prov == "faster_whisper":
        try:
            from faster_whisper import WhisperModel  # type: ignore
        except ImportError as e:
            raise VoiceUnavailable("faster-whisper is not installed on this server.") from e
        name = _env("COSMO_STT_MODEL", "base.en")
        if name not in _WHISPER:
            _WHISPER[name] = WhisperModel(name, device=_env("COSMO_STT_DEVICE", "cpu"), compute_type="int8")
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as f:
            f.write(audio)
            path = f.name
        try:
            segments, info = _WHISPER[name].transcribe(path, vad_filter=True)
            text = " ".join(s.text.strip() for s in segments)
        finally:
            os.unlink(path)
        conf = None
    else:  # private OpenAI-compatible transcription endpoint
        endpoint = _env("COSMO_STT_ENDPOINT").rstrip("/")
        if not endpoint:
            raise VoiceUnavailable("COSMO_STT_ENDPOINT is not set.")
        boundary = uuid.uuid4().hex
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{_env("COSMO_STT_MODEL", "whisper-1")}\r\n'.encode(),
                 f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech{ext}"\r\n'
                 f"Content-Type: {mime or 'application/octet-stream'}\r\n\r\n".encode() + audio + b"\r\n",
                 f"--{boundary}--\r\n".encode()]
        req = urllib.request.Request(f"{endpoint}/audio/transcriptions", data=b"".join(parts), method="POST",
                                     headers={"content-type": f"multipart/form-data; boundary={boundary}", **_auth()})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                text = json.loads(r.read().decode("utf-8")).get("text", "")
        except Exception as e:
            raise VoiceUnavailable(f"Speech server unavailable ({type(e).__name__}).") from e
        conf = None
    return {"text": text.strip(), "provider": prov, "confidence": conf, "ms": round((time.perf_counter() - t0) * 1000, 1)}
