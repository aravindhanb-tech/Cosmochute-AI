"""Sentence embeddings for routing and reranking, local and deterministic (no generative model).

  ONNX Runtime + a local encoder export when COSMO_EMBED_ONNX_DIR points at a folder holding model.onnx and
  tokenizer.json, e.g. BGE-M3 (CLS pooling, the default) or ModernBERT (COSMO_EMBED_POOLING=mean). Nothing is
  downloaded: the folder is the operator's choice.
  Otherwise: a hashed bag of words, word pairs and character n-grams (signed feature hashing, L2-normalised).
  Same text -> same vector, on every machine, with no model file at all."""

from __future__ import annotations

import hashlib
import os
import re
import threading
from pathlib import Path
from typing import Any

import numpy as np

DIM = 1024
_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {}
_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
_SUFFIX = re.compile(r"(?:ing|ed|es|s)$")


def _stem(w: str) -> str:
    return _SUFFIX.sub("", w) if len(w) > 4 else w


def _features(text: str) -> list[tuple[str, float]]:
    words = [_stem(w) for w in _WORD.findall((text or "").lower())]
    feats: list[tuple[str, float]] = [("w:" + w, 1.0) for w in words]
    feats += [("b:" + a + "_" + b, 0.8) for a, b in zip(words, words[1:])]
    for w in words:
        pad = f"<{w}>"
        for n in (3, 4):
            feats += [(f"c{n}:" + pad[i:i + n], 0.35) for i in range(max(0, len(pad) - n + 1))]
    return feats


class HashEmbedder:
    name = "hashed n-grams (built in)"

    def encode(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), DIM), dtype=np.float32)
        for row, t in enumerate(texts):
            for f, w in _features(t):
                h = hashlib.blake2b(f.encode(), digest_size=8).digest()
                idx = int.from_bytes(h[:4], "little") % DIM
                out[row, idx] += w if h[4] & 1 else -w
            n = float(np.linalg.norm(out[row]))
            if n:
                out[row] /= n
        return out


class OnnxEmbedder:
    """A local transformer encoder exported to ONNX (BGE-M3, ModernBERT, ...), run on CPU by ONNX Runtime."""

    def __init__(self, folder: Path, pooling: str = "cls"):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tok = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tok.enable_truncation(512)
        self.tok.enable_padding()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, (os.cpu_count() or 2) // 2)
        self.sess = ort.InferenceSession(str(folder / "model.onnx"), opts, providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.sess.get_inputs()}
        self.pooling = pooling
        self.name = f"{folder.name} on ONNX Runtime"

    def encode(self, texts: list[str]) -> np.ndarray:
        enc = self.tok.encode_batch(list(texts))
        ids = np.array([e.ids for e in enc], dtype=np.int64)
        mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.zeros_like(ids)
        hidden = self.sess.run(None, {k: v for k, v in feed.items() if k in self.inputs})[0]
        if self.pooling == "mean":
            m = mask[..., None].astype(np.float32)
            vec = (hidden * m).sum(1) / np.clip(m.sum(1), 1e-6, None)
        else:
            vec = hidden[:, 0]
        return (vec / np.clip(np.linalg.norm(vec, axis=1, keepdims=True), 1e-9, None)).astype(np.float32)


def embedder() -> Any:
    with _LOCK:
        if "e" not in _CACHE:
            folder = Path(os.environ.get("COSMO_EMBED_ONNX_DIR", "").strip() or "/nonexistent")
            e: Any = HashEmbedder()
            if (folder / "model.onnx").is_file() and (folder / "tokenizer.json").is_file():
                try:
                    e = OnnxEmbedder(folder, os.environ.get("COSMO_EMBED_POOLING", "cls").strip().lower())
                except Exception:          # a broken export never takes routing down: the built-in one answers
                    e = HashEmbedder()
            _CACHE["e"] = e
        return _CACHE["e"]


def encode(texts: list[str]) -> np.ndarray:
    return embedder().encode(list(texts))


def reset() -> None:
    with _LOCK:
        _CACHE.clear()
