"""Local cross-encoder reranking of retrieved passages, deterministic, nothing leaves the machine.

  COSMO_RERANK_ONNX_DIR   a local cross-encoder export (model.onnx + tokenizer.json), e.g. BGE-Reranker-v2-m3
  FlashRank               when the flashrank package is installed and COSMO_FLASHRANK_MODEL names a cached model
  built in                BM25 over the candidate passages + embedding similarity (ml.embed) + term proximity

The order only changes which passages are shown first: citations keep their numbers and documents."""

from __future__ import annotations

import math
import os
import re
import threading
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

from backend.aios.ml import embed

_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {}
_W = re.compile(r"[a-z0-9]{2,}")
_STOP = set("the a an and or of to in on for with is are was were be by as at it this that from what which how why "
            "who does do did can could would should please explain tell me about you your".split())


def _terms(t: str) -> list[str]:
    return [w for w in _W.findall((t or "").lower()) if w not in _STOP]


class _OnnxCross:
    def __init__(self, folder: Path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tok = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tok.enable_truncation(512)
        self.tok.enable_padding()
        self.sess = ort.InferenceSession(str(folder / "model.onnx"), providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.sess.get_inputs()}
        self.name = f"{folder.name} cross-encoder on ONNX Runtime"

    def score(self, q: str, passages: list[str]) -> list[float]:
        enc = self.tok.encode_batch([(q, p) for p in passages])
        feed = {"input_ids": np.array([e.ids for e in enc], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64)}
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.array([e.type_ids for e in enc], dtype=np.int64)
        logits = self.sess.run(None, {k: v for k, v in feed.items() if k in self.inputs})[0]
        return [float(x) for x in np.asarray(logits).reshape(len(passages), -1)[:, 0]]


class _Flash:
    def __init__(self, model: str):
        from flashrank import Ranker  # type: ignore[import-not-found]

        self.r = Ranker(model_name=model)
        self.name = f"FlashRank {model}"

    def score(self, q: str, passages: list[str]) -> list[float]:
        from flashrank import RerankRequest  # type: ignore[import-not-found]

        res = self.r.rerank(RerankRequest(query=q, passages=[{"id": i, "text": p} for i, p in enumerate(passages)]))
        by = {int(x["id"]): float(x["score"]) for x in res}
        return [by.get(i, 0.0) for i in range(len(passages))]


class _BuiltIn:
    name = "BM25 + embedding similarity (built in)"

    def score(self, q: str, passages: list[str]) -> list[float]:
        qt = _terms(q)
        docs = [_terms(p) for p in passages]
        n = len(docs) or 1
        avg = sum(len(d) for d in docs) / n or 1.0
        df = Counter(t for d in docs for t in set(d))
        vecs = embed.HashEmbedder().encode([q] + list(passages))
        out = []
        for i, d in enumerate(docs):
            tf = Counter(d)
            bm = sum(math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) * tf[t] * 2.2 / (tf[t] + 1.2 * (0.25 + 0.75 * len(d) / avg))
                     for t in set(qt) if tf[t])
            cover = len({t for t in qt if tf[t]}) / max(1, len(set(qt)))
            out.append(round(bm + 2.0 * cover + 1.5 * float(vecs[0] @ vecs[i + 1]), 4))
        return out


def model() -> Any:
    with _LOCK:
        if "m" not in _CACHE:
            m: Any = _BuiltIn()
            folder = Path(os.environ.get("COSMO_RERANK_ONNX_DIR", "").strip() or "/nonexistent")
            flash = os.environ.get("COSMO_FLASHRANK_MODEL", "").strip()
            try:
                if (folder / "model.onnx").is_file() and (folder / "tokenizer.json").is_file():
                    m = _OnnxCross(folder)
                elif flash:
                    m = _Flash(flash)
            except Exception:
                m = _BuiltIn()
            _CACHE["m"] = m
        return _CACHE["m"]


def rerank(query: str, passages: list[str], top_k: int | None = None) -> list[tuple[int, float]]:
    """(index, score) best first; ties keep the original order."""
    if not passages:
        return []
    scores = model().score(query, list(passages))
    order = sorted(range(len(passages)), key=lambda i: (-scores[i], i))
    return [(i, scores[i]) for i in order[:top_k or len(order)]]


def reset() -> None:
    with _LOCK:
        _CACHE.clear()
