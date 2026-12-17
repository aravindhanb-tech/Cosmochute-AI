"""Sensitivity of a model payload: Public, Internal, Confidential or Restricted.

Restricted means it may only reach a model on our own network. It is decided from:
  * the data class of every document in the payload (SharePoint metadata, folder/name markers, WayPoint/ingest classes);
  * export-control and restricted markers in the text itself (COSMO_RESTRICTED_MARKERS plus regulatory terms);
  * credentials pasted into the text (cloud keys, tokens, private keys), which never leave the network.
Anything it cannot place is treated as Restricted (fail closed).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

LEVELS = ("Public", "Internal", "Confidential", "Restricted")

# export-control and handling terms that are restricted wherever they appear
_REGULATORY = re.compile(r"\b(?:ITAR|EAR\s?99|ECCN|USML|CUI|export[-\s]controlled|export\s+control(?:led)?|"
                         r"controlled\s+unclassified|NOFORN|proprietary\s+and\s+confidential)\b", re.I)
_SECRETS = re.compile(r"(?:\bAKIA[0-9A-Z]{16}\b|\bASIA[0-9A-Z]{16}\b|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bgh[pousr]_[A-Za-z0-9]{30,}\b|"
                      r"\bgithub_pat_[A-Za-z0-9_]{40,}\b|\bglpat-[A-Za-z0-9_\-]{20,}\b|\bxox[abpr]-[A-Za-z0-9-]{10,}\b|"
                      r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b)")


@dataclass(frozen=True)
class Classification:
    level: str                     # Public | Internal | Confidential | Restricted
    data_class: str                # the strictest data class seen (model_router vocabulary)
    reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def restricted(self) -> bool:
        return self.level == "Restricted"


def _markers() -> list[str]:
    raw = os.environ.get("COSMO_RESTRICTED_MARKERS", "Restricted,ITAR,EAR,Export")
    return [m.strip() for m in raw.split(",") if m.strip()]


def _marker_hit(text: str) -> str:
    for m in _markers():
        # short acronyms (EAR, CUI) only as whole upper-case words; longer markers as whole words in any case
        rx = re.compile(rf"\b{re.escape(m)}\b") if len(m) <= 4 else re.compile(rf"\b{re.escape(m)}\b", re.I)
        if rx.search(text):
            return m
    return ""


def level_of(data_class: str) -> str:
    from backend.aios import model_router

    dc = (data_class or "general").lower()
    if dc in model_router.LOCAL_ONLY_CLASSES or model_router._RANK.get(dc, 3) >= 3:
        return "Restricted"
    if model_router._RANK.get(dc, 3) == 2:
        return "Confidential"
    if dc == "public":
        return "Public"
    return "Internal"


def classify(text: str = "", documents: Iterable[dict[str, Any]] = (), data_classes: Iterable[str] = ()) -> Classification:
    from backend.aios import model_router

    reasons: list[str] = []
    classes = [str(c).lower() for c in data_classes if c]
    for d in documents or ():
        dc = str((d or {}).get("data_class") or "").lower()
        if dc:
            classes.append(dc)
            if level_of(dc) == "Restricted":
                reasons.append(f"document classed {dc}")
    text = text or ""
    if _SECRETS.search(text):
        classes.append("restricted")
        reasons.append("contains a credential")
    hit = _REGULATORY.search(text)
    if hit:
        classes.append("export_controlled")
        reasons.append(f"mentions {hit.group(0)}")
    else:
        m = _marker_hit(text)
        if m:
            classes.append("restricted")
            reasons.append(f"marked {m}")
    known = [c for c in classes if c in model_router._RANK or c == "public"]
    if len(known) != len(classes):
        reasons.append("unrecognised data class")
    strict = model_router.strictest([c for c in classes if c != "public"]) if any(c != "public" for c in classes) else (
        "public" if classes else "general")
    return Classification(level_of(strict), strict, tuple(dict.fromkeys(reasons)))
