"""A short, readable summary of a document for the source viewer, built from its own text with plain code (no AI model).

The text a PDF or Word reader gives back contains lines that aren't prose: table-of-contents entries with dot leaders
("Steps in design process ........ 41"), tables flattened into "key: value; key: value" runs, figure captions and page
numbers. Those are dropped first. The summary is then the few sentences that carry the document's most frequent
content words, kept in the order they appear, with extra weight on the opening (abstract, introduction) and on
sentences that say what the document is for. Nothing is invented: every line of the summary is a sentence from the file.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

_STOP = set("""a about above after again against all also am an and any are as at be because been before being below between
both but by can could did do does doing down during each few for from further had has have having he her here hers herself him
himself his how i if in into is it its itself just me more most my myself no nor not now of off on once only or other our ours
ourselves out over own same she should so some such than that the their theirs them themselves then there these they this those
through to too under until up very was we were what when where which while who whom why will with would you your yours yourself
yourselves may must shall might one two three also however thus therefore within without upon via per using used use""".split())
_PURPOSE = re.compile(r"\b(?:this|the)\s+(?:document|paper|report|study|handbook|specification|plan|policy|thesis)\b|"
                      r"\b(?:purpose|objective|aim|scope|summary|in\s+conclusion|we\s+recommend|recommend(?:s|ed|ation)?)\b", re.I)
_SENT = re.compile(r"(?<=[.!?])[\"”')\]]*\s+(?=[A-Z0-9\"“(])")


def is_noise(text: str) -> bool:
    """A line that isn't prose: contents-page entries, flattened tables, captions, bare numbers."""
    t = (text or "").strip()
    if not t:
        return True
    if re.search(r"\.{5,}|…{2,}|(?:\.\s){4,}", t):                      # dot leaders of a contents page
        return True
    if len(re.findall(r"\b[\w-]+:\s", t)) >= 3 and t.count(";") >= 2:      # "and: to: states; this: that; ..."
        return True
    if re.match(r"^(?:figure|fig\.|table|page)\b[\s\d.:-]", t, re.I):
        return True
    letters = sum(c.isalpha() for c in t)
    return letters < 0.55 * len(t)


def clean_heading(section: str) -> str:
    """'s25 Steps in design process ........ 41' -> 'Steps in design process'."""
    h = re.sub(r"^\s*s\d+\s+", "", section or "")
    h = re.sub(r"[.…\s]{3,}\d*\s*$", "", h)
    h = re.sub(r"\s+\d{1,4}\s*$", "", h)
    h = re.sub(r"\s+", " ", h).strip(" ·:-")
    if re.search(r"[.!?]\s+\S|[.!?]$", h) or len(h.split()) > 9 or re.search(r"[a-z]$", h) and len(h) >= 60:
        return ""                                       # a sentence or a cut-off line, not a heading
    if re.fullmatch(r"(?i)(?:page|pages|part|chunk|section|figure|table|fig\.?)(?:\s*[\d.]+)?", h):
        return ""                                       # a chunk label from the PDF reader, not a heading
    return h if 3 <= len(h) <= 90 and not is_noise(h) and sum(c.isalpha() for c in h) >= 3 else ""


def _sentences(passages: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for p in passages:
        body = re.sub(r"-\s*\n\s*", "", str(p.get("text") or ""))           # words hyphenated across lines
        body = re.sub(r"\s+", " ", body).strip()
        body = re.sub(r"\b([a-z]{2,})- ([a-z]{2,})\b", r"\1\2", body)            # "manage- ment" -> "management"
        if is_noise(body):
            continue
        for s in _SENT.split(body):
            s = s.strip()
            words = re.findall(r"[A-Za-z][A-Za-z'-]+", s)
            if 9 <= len(words) <= 70 and not is_noise(s) and s[0].isupper() and s[-1] in ".!?\"”)":
                out.append(s)
    return out


def summarize(passages: list[dict[str, Any]], title: str = "", limit: int = 5) -> dict[str, Any]:
    sents = _sentences(passages)
    seen: set[str] = set()
    uniq = [s for s in sents if not (s.lower() in seen or seen.add(s.lower()))]
    words = [w.lower() for s in uniq for w in re.findall(r"[A-Za-z][A-Za-z-]{2,}", s) if w.lower() not in _STOP]
    freq = Counter(words)
    title_words = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z-]{2,}", re.sub(r"[_.]", " ", title or ""))} - _STOP
    n = max(1, len(uniq))

    def score(i: int, s: str) -> float:
        ws = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z-]{2,}", s) if w.lower() not in _STOP]
        if not ws:
            return 0.0
        base = sum(freq[w] for w in set(ws)) / (len(ws) ** 0.5)
        base *= 1.0 + 0.4 * len(title_words & set(ws))
        if i < 0.15 * n:
            base *= 1.5
        if _PURPOSE.search(s):
            base *= 1.4
        return base

    ranked = sorted(range(len(uniq)), key=lambda i: score(i, uniq[i]), reverse=True)[:limit]
    summary = [uniq[i] if len(uniq[i]) <= 320 else uniq[i][:317].rsplit(" ", 1)[0] + "…" for i in sorted(ranked)]
    sections: list[str] = []
    for p in passages:
        h = clean_heading(str(p.get("section") or ""))
        if h and h.lower() not in (x.lower() for x in sections):
            sections.append(h)
    topics = [w for w, _ in freq.most_common(40) if len(w) > 3 and not w.isdigit()][:8]
    return {"summary": summary, "sections": sections[:12], "topics": topics}


def attach(result: dict[str, Any]) -> dict[str, Any]:
    """Add summary / sections / topics to a source-viewer payload, and drop non-prose passages from what it shows."""
    if not isinstance(result, dict) or not result.get("allowed"):
        return result
    passages = [p for p in result.get("passages") or [] if isinstance(p, dict)]
    if not passages or result.get("kind") == "teams_channel":
        return result
    s = summarize(passages, str(result.get("title") or result.get("doc_id") or ""))
    clean = [{**p, "section": clean_heading(str(p.get("section") or "")) or str(p.get("section") or "")}
             for p in passages if not is_noise(str(p.get("text") or ""))]
    excerpt = str(result.get("highlighted_excerpt") or "")
    return {**result, **s, "passages": clean or passages[:3],
            "highlighted_excerpt": "" if is_noise(excerpt) else excerpt}
