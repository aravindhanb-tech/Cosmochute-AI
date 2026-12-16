"""Section-aware, table-aware chunking for released documents.

Input: reader passages ({section, label, text}). A passage with a `label` is one table row (the readers
emit one per row); anything else is running text of a section.

Output chunks of roughly MIN_WORDS..MAX_WORDS words:
  * text is packed sentence by sentence and never crosses a section boundary;
  * consecutive chunks of one section overlap by about OVERLAP_WORDS words, so a fact that straddles
    a boundary is still retrievable whole;
  * table rows of one section are grouped into table chunks that split only between rows, never
    inside a row, so a requirement row keeps its ID, value and units together;
  * every chunk has a stable id: sha256(source_ref | revision | section_path | kind | seq), so it
    stays the same across re-syncs of the same revision and changes when the revision changes.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

MIN_WORDS = 250
MAX_WORDS = 500
OVERLAP_WORDS = 50
_SENT = re.compile(r"(?<=[.!?;])\s+(?=[A-Z0-9(\"'])")
_NUMBERED = re.compile(r"^s?(\d+(?:\.\d+)*)\s+(.*)$")


@dataclass
class Chunk:
    chunk_id: str
    seq: int
    kind: str                      # text | table
    section: str                   # the nearest heading
    section_path: list[str] = field(default_factory=list)
    text: str = ""
    words: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {"chunk_id": self.chunk_id, "seq": self.seq, "kind": self.kind, "section": self.section,
                "section_path": self.section_path, "text": self.text, "words": self.words}


def _words(s: str) -> int:
    return len(s.split())


def section_path(title: str, section: str, seen: dict[str, str]) -> list[str]:
    """'s3.2 Loads' with '3 Structure' seen earlier -> [title, '3 Structure', '3.2 Loads']."""
    path = [title] if title else []
    m = _NUMBERED.match(section or "")
    if not m:
        return path + ([section] if section else [])
    num, name = m.group(1), m.group(2)
    seen[num] = f"{num} {name}".strip()
    parts = num.split(".")
    for i in range(1, len(parts)):
        parent = ".".join(parts[:i])
        if parent in seen:
            path.append(seen[parent])
    path.append(seen[num])
    return path


def _pack_sentences(text: str) -> list[str]:
    """Pack sentences into MIN..MAX word windows with ~OVERLAP word overlap."""
    sents = [s.strip() for s in _SENT.split(re.sub(r"\s+", " ", text).strip()) if s.strip()]
    # a run-on "sentence" longer than MAX is cut on word boundaries
    flat: list[str] = []
    for s in sents:
        w = s.split()
        if len(w) <= MAX_WORDS:
            flat.append(s)
        else:
            flat += [" ".join(w[i:i + MAX_WORDS - OVERLAP_WORDS]) for i in range(0, len(w), MAX_WORDS - OVERLAP_WORDS)]
    out: list[str] = []
    cur: list[str] = []
    n = 0
    for s in flat:
        sw = _words(s)
        if cur and n + sw > MAX_WORDS:
            out.append(" ".join(cur))
            # carry the tail sentences (~OVERLAP words) into the next window
            tail: list[str] = []
            t = 0
            for prev in reversed(cur):
                if t + _words(prev) > OVERLAP_WORDS and tail:
                    break
                tail.insert(0, prev)
                t += _words(prev)
                if t >= OVERLAP_WORDS:
                    break
            cur, n = (tail, t) if t < MAX_WORDS // 2 else ([], 0)
        cur.append(s)
        n += sw
    if cur:
        tail_text = " ".join(cur)
        # fold a short remainder into the previous chunk when that keeps it under MAX
        if out and _words(tail_text) < MIN_WORDS // 2 and _words(out[-1]) + _words(tail_text) <= MAX_WORDS + OVERLAP_WORDS:
            prev = out.pop()
            merged = prev + " " + " ".join(x for x in cur if x not in prev)
            out.append(merged.strip())
        else:
            out.append(tail_text)
    return out


def _pack_rows(rows: list[str]) -> list[str]:
    out, cur, n = [], [], 0
    for r in rows:
        rw = _words(r)
        if cur and n + rw > MAX_WORDS:
            out.append("\n".join(cur))
            cur, n = [], 0
        cur.append(r)
        n += rw
    if cur:
        out.append("\n".join(cur))
    return out


def chunk_passages(passages: list[dict[str, Any]], *, title: str, source_ref: str, revision: str) -> list[Chunk]:
    """Group reader passages by section (keeping order), then pack text and table rows separately."""
    groups: list[tuple[str, str, list[str]]] = []          # (section, kind, items)
    for p in passages:
        text = (p.get("text") or "").strip()
        if not text:
            continue
        section = str(p.get("section") or "").strip()
        kind = "table" if p.get("label") else "text"
        if groups and groups[-1][0] == section and groups[-1][1] == kind:
            groups[-1][2].append(text)
        else:
            groups.append((section, kind, [text]))
    seen: dict[str, str] = {}
    chunks: list[Chunk] = []
    per_key: dict[str, int] = {}
    for section, kind, items in groups:
        path = section_path(title, section, seen)
        bodies = _pack_rows(items) if kind == "table" else _pack_sentences(" ".join(items))
        for body in bodies:
            key = f"{' > '.join(path)}|{kind}"
            i = per_key.get(key, 0)
            per_key[key] = i + 1
            cid = hashlib.sha256(f"{source_ref}|{revision}|{key}|{i}".encode()).hexdigest()[:24]
            chunks.append(Chunk(chunk_id=cid, seq=len(chunks), kind=kind, section=section or (path[-1] if path else ""),
                                section_path=path, text=body, words=_words(body)))
    return chunks
