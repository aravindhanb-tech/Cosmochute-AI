"""A Teams message body (Graph returns HTML) as the safe Markdown subset the chat renders, keeping how it was sent:
tables stay tables, line breaks and lists stay, bold/italic stay, links only when they are https, @mentions as @Name,
images and cards as a short note. Everything else (scripts, styles, raw HTML, attributes) is dropped; text is
escaped so a message can never inject markup into the answer. The result is still untrusted text (scanned by caller)."""

from __future__ import annotations

import re
from html import unescape
from html.parser import HTMLParser

_BLOCK = {"p", "div", "section", "article", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "pre"}
_SKIP = {"script", "style", "head", "title", "template", "svg"}


def _esc(t: str) -> str:
    t = t.replace("\\", "\\\\").replace("`", "'").replace("<", "‹").replace(">", "›")
    return re.sub(r"([*_\[\]|])", r"\\\1", t)


class _Md(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.table: list[list[str]] | None = None
        self.cell: list[str] | None = None
        self.link: str | None = None
        self.list_depth = 0

    def _emit(self, s: str) -> None:
        (self.cell if self.cell is not None else self.out).append(s)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag in _SKIP:
            self.skip += 1
        elif self.skip:
            return
        elif tag == "table":
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.table.append([])
        elif tag in ("td", "th") and self.table is not None:
            self.cell = []
        elif tag == "br":
            self._emit(" " if self.cell is not None else "\n")
        elif tag in _BLOCK:
            self._emit("\n")
        elif tag in ("ul", "ol"):
            self.list_depth += 1
            self._emit("\n")
        elif tag == "li":
            self._emit("\n- ")
        elif tag in ("b", "strong"):
            self._emit("**")
        elif tag in ("i", "em"):
            self._emit("_")
        elif tag == "a":
            href = a.get("href") or ""
            self.link = href if href.startswith("https://") else None
            if self.link:
                self._emit("[")
        elif tag == "img":
            alt = (a.get("alt") or "").strip()
            self._emit(f"_(image{': ' + _esc(alt) if alt and alt.lower() != 'image' else ''})_")
        elif tag == "attachment":
            self._emit("_(attachment)_")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif self.skip:
            return
        elif tag in ("td", "th") and self.table is not None and self.cell is not None:
            if self.table:
                self.table[-1].append(re.sub(r"\s+", " ", "".join(self.cell)).strip())
            self.cell = None
        elif tag == "table" and self.table is not None:
            rows = [r for r in self.table if any(c for c in r)]
            self.table = None
            if rows:
                w = max(len(r) for r in rows)
                rows = [r + [""] * (w - len(r)) for r in rows]
                lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * w] + ["| " + " | ".join(r) + " |" for r in rows[1:]]
                self.out.append("\n\n" + "\n".join(lines) + "\n\n")
        elif tag in _BLOCK:
            self._emit("\n")
        elif tag in ("ul", "ol"):
            self.list_depth = max(0, self.list_depth - 1)
            self._emit("\n")
        elif tag in ("b", "strong"):
            self._emit("**")
        elif tag in ("i", "em"):
            self._emit("_")
        elif tag == "a" and self.link:
            self._emit(f"]({self.link})")
            self.link = None

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        self._emit(_esc(re.sub(r"[ \t\r\n]+", " ", data)))


def to_markdown(html: str, limit: int = 3000) -> str:
    """The message as Markdown, as it was formatted in Teams. Empty when there's no text."""
    if not html:
        return ""
    html = re.sub(r"<at\b[^>]*>(.*?)</at>", lambda m: "@" + re.sub(r"<[^>]+>", "", m.group(1)), html, flags=re.I | re.S)
    if "<" not in html:
        return _esc(unescape(html)).strip()[:limit]
    p = _Md()
    try:
        p.feed(html)
        p.close()
    except Exception:
        return ""
    text = "".join(p.out)
    text = re.sub(r"\*\*\s*\*\*|_\s*_(?!\()", "", text)          # empty emphasis left by styling-only tags
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:limit]


def is_rich(md: str) -> bool:
    """Worth showing as sent (a table, several lines or a list) rather than as a one-line quote."""
    return bool(md) and ("\n|" in "\n" + md or md.count("\n") >= 1)
