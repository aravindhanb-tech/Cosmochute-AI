"""Citation validation. Every citation in a reply must point at a passage that was actually retrieved
for this request, from a source the caller may read. A reply with no valid citation is replaced by a
refusal, and the question is logged as unanswered for the regression eval suite."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

REFUSAL = "I can't answer that from a released source you have access to, so I won't guess."


@dataclass
class Citation:
    n: int
    cite: str                # connector reference the UI can open (m365:<drive>:<item>, waypoint:..., pr:..)
    title: str
    revision: str
    section: str
    quote: str
    url: str = ""
    release_status: str = "released"
    data_class: str = "general"

    def label(self) -> str:
        bits = [self.title]
        if self.revision:
            bits.append(f"rev {self.revision}")
        if self.section:
            import re

            from backend.aios.doc_summary import clean_heading

            parts = [clean_heading(x) for x in re.split(r",\s+(?=s\d+\s)", self.section)]
            parts = [x for x in parts if x][:2]                # contents-page leaders and chunk ids never reach the label
            if parts:
                bits.append("§ " + ", ".join(parts))
        return " · ".join(bits)


@dataclass
class Validation:
    ok: bool
    valid: list[Citation] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def validate(answer: str, citations: list[Citation], retrieved: dict[str, list[dict[str, str]]],
             require_released: bool = True) -> Validation:
    """`retrieved` maps cite -> passages ({section, text}) actually fetched in this request."""
    valid: list[Citation] = []
    dropped: list[str] = []
    for c in citations:
        passages = retrieved.get(c.cite)
        if passages is None:
            dropped.append(f"[{c.n}] not retrieved in this request")
            continue
        if require_released and c.release_status != "released":
            dropped.append(f"[{c.n}] {c.title} is {c.release_status}, not released")
            continue
        sec_ok = not c.section or any(_norm(p.get("section", "")) == _norm(c.section) for p in passages)
        quote_ok = not c.quote or any(_norm(c.quote)[:120] in _norm(p.get("text", "")) for p in passages)
        if sec_ok and quote_ok:
            valid.append(c)
        else:
            dropped.append(f"[{c.n}] section/quote not found in {c.title}")
    used = {int(m) for m in re.findall(r"\[(\d+)\]", answer or "")}
    if used:
        valid = [c for c in valid if c.n in used]
    return Validation(ok=bool(valid), valid=valid, dropped=dropped)


def to_source_cards(cits: list[Citation], tool_id: str, tool_name: str) -> list[dict[str, Any]]:
    return [{"cite": c.cite, "title": c.title, "label": f"[{c.n}] {c.label()}", "kind": tool_name, "tool_id": tool_id,
             "tool_name": tool_name, "url": c.url, "revision": c.revision, "section": c.section} for c in cits]
