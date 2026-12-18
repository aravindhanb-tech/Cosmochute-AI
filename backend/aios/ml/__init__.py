"""Specialised local ML for the Enterprise OS: no generative model anywhere in tool execution or approvals.

  ml.embed     sentence embeddings (BGE-M3 / ModernBERT on ONNX Runtime, or built-in hashed n-grams)
  ml.intent    semantic router -> deterministic workflows (SetFit-style head; documents never get operational questions)
  ml.entities  GLiNER / spaCy / patterns for entities; RapidFuzz identity resolution and cross-app linking
  ml.rerank    cross-encoder reranking (BGE-Reranker-v2-m3 on ONNX Runtime, FlashRank, or built-in BM25 + embeddings)
  ml.risk      Isolation Forest CI pipeline risk; WayPoint milestone risk
Voice (Faster-Whisper, mic only) lives in backend.aios.voice; the optional small model (Granite / Ministral) in
backend.aios.slm, which never executes tools or approves anything."""

from __future__ import annotations

from typing import Any


def status() -> dict[str, Any]:
    """What each ML piece runs on right now (for /api/ml/status and the diagnostics skill)."""
    from backend.aios.ml import embed, entities, intent, rerank

    def _has(mod: str) -> bool:
        try:
            __import__(mod)
            return True
        except Exception:
            return False

    from backend.aios.voice import adapters

    return {"embeddings": embed.embedder().name, "router": intent.route("status check").backend or intent._fit()["backend"],
            "entities": entities.backend(), "identity_resolution": "RapidFuzz" if _has("rapidfuzz") else "unavailable",
            "reranker": rerank.model().name, "risk": "Isolation Forest (scikit-learn)" if _has("sklearn") else "unavailable",
            "speech_to_text": adapters.config()["stt"], "onnxruntime": _has("onnxruntime"), "generative_model_in_tools": False}
