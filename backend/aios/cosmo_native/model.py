"""Cosmo native model: a small neural tool-selection model trained from scratch on our own data.

Architecture (fastText-style, pure Python, CPU, no dependencies):
  input  = hashed word unigrams + bigrams + character 3-grams (robust to typos like "inmo", "explian")
           + session-state tokens (what the conversation is focused on) + scope token
  hidden = mean of D-dimensional learned embeddings of those features
  output = K independent sigmoids, one per tool plus "none" (multi-label: one question may need several tools)
Trained with SGD on binary cross-entropy. Saved as gzipped JSON under state/models/cosmo-native/.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import random
import re
from pathlib import Path
from typing import Any

BUCKETS = 1 << 16
DIM = 24
_WORD = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*|[#!]\d+")


def _h(tok: str) -> int:
    return int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=4).digest(), "big") % BUCKETS


def features(q: str, state_tags: list[str] | None = None, scope: str = "all") -> list[int]:
    words = _WORD.findall((q or "").lower())
    toks = [f"w:{w}" for w in words]
    toks += [f"b:{a}_{b}" for a, b in zip(words, words[1:])]
    for w in words:
        if not w.isdigit():
            pad = f"<{w}>"
            toks += [f"c:{pad[i:i + 3]}" for i in range(len(pad) - 2)]
    if re.search(r"\b(?:REQ|[A-Z]{2,6})-[A-Z]{0,6}-?\d{2,}\b", q or ""):
        toks.append("x:req_id")
    if re.search(r"(?:#|\bpr\s*#?|\bissue\s*#?)\d+", q or "", re.I):
        toks.append("x:number")
    if re.search(r"\b\w+\.(?:pdf|docx|xlsx)\b|\b[A-Z]{2,}-[A-Z]{2,}-[A-Z]{2,}-\d{3}\b", q or ""):
        toks.append("x:doc_id")
    toks += [f"s:{t}" for t in (state_tags or ["none"])]
    toks.append(f"scope:{scope}")
    return sorted({_h(t) for t in toks})


class Model:
    def __init__(self, labels: list[str], seed: int = 7):
        self.labels = labels
        self.k = len(labels)
        self.emb: dict[int, list[float]] = {}
        rnd = random.Random(seed)
        self.W = [[rnd.uniform(-0.1, 0.1) for _ in range(DIM)] for _ in range(self.k)]
        self.b = [0.0] * self.k
        self.meta: dict[str, Any] = {}

    def _vec(self, f: int, create: bool) -> list[float] | None:
        v = self.emb.get(f)
        if v is None and create:
            r = random.Random(f)
            v = self.emb[f] = [r.uniform(-0.1, 0.1) for _ in range(DIM)]
        return v

    def _hidden(self, feats: list[int], create: bool = False) -> tuple[list[float], list[list[float]]]:
        vecs = [v for v in (self._vec(f, create) for f in feats) if v is not None]
        if not vecs:
            return [0.0] * DIM, []
        n = len(vecs)
        return [sum(v[d] for v in vecs) / n for d in range(DIM)], vecs

    def predict(self, feats: list[int]) -> dict[str, float]:
        h, _ = self._hidden(feats)
        out = {}
        for j in range(self.k):
            z = self.b[j] + sum(w * x for w, x in zip(self.W[j], h))
            out[self.labels[j]] = 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))
        return out

    def train(self, data: list[tuple[list[int], set[str]]], epochs: int = 12, lr: float = 0.6, seed: int = 7) -> list[float]:
        rnd = random.Random(seed)
        idx = {l: i for i, l in enumerate(self.labels)}
        losses = []
        for ep in range(epochs):
            rnd.shuffle(data)
            a = lr * (1 - ep / (epochs + 1))
            total = 0.0
            for feats, ys in data:
                h, vecs = self._hidden(feats, create=True)
                y = [0.0] * self.k
                for l in ys:
                    y[idx[l]] = 1.0
                dh = [0.0] * DIM
                for j in range(self.k):
                    Wj = self.W[j]
                    z = self.b[j] + sum(w * x for w, x in zip(Wj, h))
                    p = 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))
                    total -= math.log(p + 1e-9) if y[j] else math.log(1 - p + 1e-9)
                    g = p - y[j]
                    if abs(g) < 1e-4:
                        continue
                    for d in range(DIM):
                        dh[d] += g * Wj[d]
                        Wj[d] -= a * g * h[d]
                    self.b[j] -= a * g
                if vecs:
                    s = a / len(vecs)
                    for v in vecs:
                        for d in range(DIM):
                            v[d] -= s * dh[d]
            losses.append(round(total / max(1, len(data)), 4))
        return losses

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        blob = {"labels": self.labels, "dim": DIM, "buckets": BUCKETS, "W": self.W, "b": self.b, "meta": self.meta,
                "emb": {str(k): [round(x, 5) for x in v] for k, v in self.emb.items()}}
        with gzip.open(path, "wt", encoding="utf-8") as f:
            json.dump(blob, f)

    @classmethod
    def load(cls, path: Path) -> "Model":
        with gzip.open(path, "rt", encoding="utf-8") as f:
            blob = json.load(f)
        if blob.get("dim") != DIM or blob.get("buckets") != BUCKETS:
            raise ValueError("model file was built with different settings; retrain it")
        m = cls(blob["labels"])
        m.W, m.b, m.meta = blob["W"], blob["b"], blob.get("meta", {})
        m.emb = {int(k): v for k, v in blob["emb"].items()}
        return m
