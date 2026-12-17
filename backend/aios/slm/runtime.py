"""Cosmo Model serving adapter (our own fine-tuned small open-weight OS-loop model).

Configured only through the environment (nothing is hard-coded; COSMO_SLM_* names are still accepted):
  COSMO_MODEL_PROVIDER   openai | vllm | ollama | onnx | none          (default none -> deterministic planner)
  COSMO_MODEL_ENDPOINT   base URL of the local / VPC server (openai/vllm: .../v1 ; ollama: http://host:11434)
  COSMO_MODEL_NAME       served model / checkpoint name (a promoted checkpoint in state/slm/registry.json wins)
  COSMO_MODEL_API_KEY    optional bearer for a private endpoint
  COSMO_MODEL_ONNX_PATH  model folder for onnxruntime-genai (provider onnx)
  COSMO_MODEL_TIMEOUT_MS default 4000
The SLM runs inside our own boundary, so it may see restricted text. Nothing here ever calls a public cloud.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROVIDERS = ("openai", "vllm", "ollama", "onnx")


@dataclass
class SLMResult:
    text: str
    provider: str
    model: str
    ms: float
    confidence: float | None = None      # mean token probability when the server returns logprobs


class SLMUnavailable(RuntimeError):
    pass


def _registry_path() -> Path:
    from backend.core import store

    return Path(store.STATE_DIR) / "slm" / "registry.json"


def env(name: str, default: str = "") -> str:
    """COSMO_MODEL_* (Cosmo Model) with the older COSMO_SLM_* names still honoured."""
    v = os.environ.get(f"COSMO_MODEL_{name}")
    if v is None or not v.strip():
        v = os.environ.get(f"COSMO_SLM_{name}", default)
    return (v or default).strip()


def active_model() -> str:
    """The promoted checkpoint (eval-gated) wins over COSMO_SLM_MODEL."""
    try:
        reg = json.loads(_registry_path().read_text("utf-8"))
        if reg.get("active", {}).get("model"):
            return str(reg["active"]["model"])
    except (OSError, ValueError):
        pass
    return env("NAME") or env("MODEL")


def config() -> dict[str, Any]:
    from backend.core.config import load_env

    load_env()
    provider = env("PROVIDER", "none").lower()
    return {"provider": provider if provider in PROVIDERS else "none", "endpoint": env("ENDPOINT").rstrip("/"),
            "model": active_model(), "timeout": int(env("TIMEOUT_MS", "4000") or 4000) / 1000}


def available() -> bool:
    c = config()
    if c["provider"] == "onnx":
        return bool(env("ONNX_PATH"))
    return c["provider"] != "none" and bool(c["endpoint"]) and bool(c["model"])


def _post(url: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
    headers = {"content-type": "application/json"}
    key = env("API_KEY")
    if key:
        headers["authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def complete(system: str, user: str, *, max_tokens: int = 256, json_mode: bool = False, temperature: float = 0.0) -> SLMResult:
    """One chat completion from the internal SLM. Raises SLMUnavailable when none is configured or it fails."""
    c = config()
    if not available():
        raise SLMUnavailable("no internal model configured")
    t0 = time.perf_counter()
    try:
        if c["provider"] in ("openai", "vllm"):
            body: dict[str, Any] = {"model": c["model"], "temperature": temperature, "max_tokens": max_tokens, "logprobs": True,
                                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            from backend.aios.llm_loop import guard_llm_call

            guard_llm_call()          # COSMO_LLM=off refuses; otherwise counted
            res = _post(f"{c['endpoint']}/chat/completions", body, c["timeout"])
            ch = (res.get("choices") or [{}])[0]
            text = (ch.get("message") or {}).get("content") or ""
            lps = [t.get("logprob") for t in ((ch.get("logprobs") or {}).get("content") or []) if t.get("logprob") is not None]
            conf = round(sum(2.718281828 ** lp for lp in lps) / len(lps), 3) if lps else None
        elif c["provider"] == "ollama":
            body = {"model": c["model"], "stream": False, "options": {"temperature": temperature, "num_predict": max_tokens},
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
            if json_mode:
                body["format"] = "json"
            res = _post(f"{c['endpoint']}/api/chat", body, c["timeout"])
            text, conf = (res.get("message") or {}).get("content") or "", None
        else:  # onnx (onnxruntime-genai), loaded lazily
            text, conf = _onnx(system, user, max_tokens), None
    except SLMUnavailable:
        raise
    except Exception as e:  # any transport / runtime failure -> caller uses deterministic rules
        raise SLMUnavailable(f"{type(e).__name__}: {str(e)[:120]}") from e
    return SLMResult(text.strip(), c["provider"], c["model"], round((time.perf_counter() - t0) * 1000, 1), conf)


_ONNX: dict[str, Any] = {}


def _onnx(system: str, user: str, max_tokens: int) -> str:
    try:
        import onnxruntime_genai as og  # type: ignore
    except ImportError as e:
        raise SLMUnavailable("onnxruntime-genai is not installed") from e
    path = env("ONNX_PATH")
    if path not in _ONNX:
        model = og.Model(path)
        _ONNX[path] = (model, og.Tokenizer(model))
    model, tok = _ONNX[path]
    params = og.GeneratorParams(model)
    params.set_search_options(max_length=max_tokens + 512, temperature=0.0)
    gen = og.Generator(model, params)
    gen.append_tokens(tok.encode(f"<|system|>{system}<|end|><|user|>{user}<|end|><|assistant|>"))
    out: list[int] = []
    while not gen.is_done() and len(out) < max_tokens:
        gen.generate_next_token()
        out.append(gen.get_next_tokens()[0])
    return tok.decode(out)


def parse_json(text: str) -> Any:
    """First JSON object in a model reply (small models sometimes wrap it in prose or fences)."""
    s = text.strip()
    if s.startswith("```"):
        s = s.strip("`")
        s = s[s.find("{"):] if "{" in s else s
    start, depth = s.find("{"), 0
    if start < 0:
        raise ValueError("no JSON object")
    for i in range(start, len(s)):
        depth += {"{": 1, "}": -1}.get(s[i], 0)
        if depth == 0:
            return json.loads(s[start:i + 1])
    raise ValueError("unterminated JSON object")
