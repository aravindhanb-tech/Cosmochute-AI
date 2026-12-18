"""Does this message continue the conversation, or start something new? Decided by meaning, not by trigger words.

A message continues when what it is about is already in the conversation: its content words appear (fuzzily, so
"systems" ~ "system", "simulators" ~ "simulator") in what the conversation has covered (earlier questions, the items
listed, the passages read), or it is close to that in embedding space (ml.embed). A message with no content words of
its own ("explain more", "who attended?", "summarize it") can only be about what is already on screen.
A message that brings two or more new subjects ("simulator system on the MMX rover") starts a new topic, whatever
pronouns it uses ("find it")."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

import numpy as np

from backend.aios.ml import embed

# English function words and request verbs: they carry no subject, so they never decide a topic
_STOP = set("""a an the and or but nor so yet of to in on at by for from with about into onto over under than then
this that these those it its it's they them their there here what which who whom whose when where why how is are was were be
been being am do does did done doing have has had having can could would should will shall may might must i me my mine we us
our you your yours he him his she her hers please pls just only also again more most less any some all each every no not
want wanted need needed like know tell show give get find look see let make help explain explaining describe summarize
summarise summary brief briefly detail details detailed elaborate expand say says said mean means meaning okay ok yes
thanks thank hi hello hey now still really very much many one ones thing things stuff something anything everything
latest recent new same other another first second third last next previous above below""".split())
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9\-]{1,}|\d{2,}")


def content_terms(text: str) -> list[str]:
    out = []
    for w in _TOKEN.findall(text or ""):
        lw = w.lower().strip("-")
        if lw not in _STOP and len(lw) > 1 and lw not in out:
            out.append(lw)
    return out


def _known(term: str, vocab: set[str]) -> bool:
    if term in vocab:
        return True
    from rapidfuzz import fuzz

    stem = term[:-1] if term.endswith("s") and len(term) > 4 else term
    for v in vocab:
        if abs(len(v) - len(term)) > 4:
            continue
        if v.startswith(stem) or term.startswith(v[:-1] if v.endswith("s") and len(v) > 4 else v):
            if min(len(v), len(term)) >= 4:
                return True
        if len(term) >= 5 and fuzz.ratio(term, v) >= 88:
            return True
    return False


@dataclass(frozen=True)
class Decision:
    continues: bool
    new_terms: tuple[str, ...]
    known_share: float
    similarity: float
    why: str


def decide(q: str, context: Iterable[str]) -> Decision:
    ctx = [c for c in context if c and str(c).strip()]
    terms = content_terms(q)
    if not terms:
        return Decision(True, (), 1.0, 1.0, "names nothing new: it is about what is already on screen")
    if not ctx:
        return Decision(False, tuple(terms), 0.0, 0.0, "nothing earlier to continue")
    vocab = {t for c in ctx for t in content_terms(c)}
    known = [t for t in terms if _known(t, vocab)]
    new = tuple(t for t in terms if t not in known)
    share = len(known) / len(terms)
    v = embed.HashEmbedder().encode([q, " ".join(ctx)[:6000]])
    sim = float(np.clip(v[0] @ v[1], -1, 1))
    if share >= 0.5:
        return Decision(True, new, round(share, 2), round(sim, 3), "most of what it asks about is already in the conversation")
    if len(new) <= 1 and sim >= 0.3:
        return Decision(True, new, round(share, 2), round(sim, 3), "close to what the conversation is about")
    return Decision(False, new, round(share, 2), round(sim, 3), f"brings new subjects: {', '.join(new[:4])}")


def document_covers(cite: str, new_terms: Iterable[str]) -> bool:
    """Whether the document already read in this conversation (its text is still in the reader's short-lived cache)
    mentions most of the new subjects. No read happens here: an uncached document says no."""
    terms = [t for t in new_terms if t]
    if not terms or not str(cite).startswith("m365:"):
        return False
    try:
        import time as _t

        from backend.connectors import m365_client

        _, d, i = str(cite).split(":", 2)
        hit = m365_client._TEXT_CACHE.get(f"{d}:{i}")
        if not hit or hit[0] < _t.time():
            return False
        vocab = set(content_terms(" ".join(str(p.get("text") or "") for p in hit[1])[:400_000]))
    except Exception:
        return False
    return sum(1 for t in terms if _known(t, vocab)) / len(terms) >= 0.67
