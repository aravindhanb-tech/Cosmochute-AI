"""Questions about documents in SharePoint and OneDrive, answered live with the user's own Microsoft sign-in.

Microsoft Search finds candidate files (driveItems only: chats are never searched), the best matches are
downloaded and read on demand (PDF, Word, Excel and text files, whether or not they were synced into the local
index), and the answer quotes the passages that match the question, with citations checked against the text
actually read in this request. Nothing is guessed: when no file matches, or a file can't be read, the answer says
which SharePoint / OneDrive locations were searched."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from backend.aios import citations, untrusted
from backend.aios.citations import Citation
from backend.aios.doc_summary import is_noise
from backend.core.store import append_audit
from backend.qa.readers import SUSPICIOUS

_ROUTE = {"sharepoint", "onedrive", "microsoft", "365", "m365", "office", "document", "documents", "doc", "docs", "file", "files",
          "pdf", "pdfs", "folder", "folders", "library", "libraries", "site", "sites", "find", "search", "show", "list", "open",
          "read", "what", "which", "whats", "does", "do", "did", "say", "says", "said", "about", "tell", "me", "my", "our", "the",
          "a", "an", "in", "on", "of", "for", "is", "are", "was", "were", "i", "have", "has", "any", "there", "from", "to", "and",
          "with", "please", "can", "could", "you", "give", "summary", "summarize", "summarise", "explain", "inside", "contain",
          "contains", "content", "contents", "it", "this", "that", "these", "those", "all", "some", "how", "where", "who", "when",
          "why", "be", "by", "at", "or", "as", "get", "into", "stored", "saved", "uploaded", "shared", "written", "mention",
          "mentioned", "mentions", "describe", "describes", "overview", "brief", "key", "main", "points", "details", "detail",
          "info", "information", "available", "latest", "recent", "new", "current", "version", "word", "excel", "named", "called"}
_LIST_RX = re.compile(r"^\s*(?:list|show|find|search|locate|which|what)\b.*\b(?:documents?|docs|files?|pdfs?)\b|"
                      r"\b(?:do\s+i\s+have|are\s+there|is\s+there)\s+(?:any\s+)?(?:\w+\s+){0,2}(?:documents?|docs|files?|pdfs?)\b", re.I)
_CONTENT = re.compile(r"\b(?:say|says|said|about|explain\w*|summar\w*|describ\w*|mean\w*|contain\w*|inside|why|how|"
                      r"requirements?|value|limit|state[sd]?|define[sd]?|covers?)\b|\bwhat\s+is\s+in\b", re.I)


class _List:
    """Is the question asking which files exist (a listing), not what a file says?"""

    @staticmethod
    def search(q: str) -> bool:
        return bool(_LIST_RX.search(q or "")) and not _CONTENT.search(q or "")


_LIST = _List()
_RECENT = re.compile(r"\b(?:recent(?:ly)?|lately|latest|last\s+(?:few\s+)?(?:days?|weeks?)|this\s+week|today|"
                     r"(?:worked|working|edited|opened|touched|changed)\s+on|i\s+(?:edited|opened|worked|changed|touched))\b", re.I)
_RECENT_FILLER = {"work", "worked", "working", "edit", "edited", "opened", "open", "touched", "changed", "recently", "lately",
                  "week", "today", "last", "few", "days", "day", "weeks", "been", "on"}


_SHARED = re.compile(r"\bshared\s+(?:with|to)\s+me\b|\b(?:someone|anyone|others?|people|colleagues?)\s+(?:has\s+|have\s+)?shared\b|"
                     r"\bsent\s+me\b.*\b(?:files?|documents?|docs)\b", re.I)


_META = re.compile(r"\bwho\s+(?:last\s+)?(?:edited|modified|changed|updated|created|wrote|authored|uploaded|made|owns)\b|"
                   r"\bwhen\s+was\b.{0,60}\b(?:modified|edited|updated|changed|created|uploaded)\b|"
                   r"\b(?:last\s+(?:modified|edited|updated|changed)|file\s+details|who\s+is\s+the\s+(?:owner|author))\b", re.I)
_COMPARE = re.compile(r"\b(?:compare|comparison|versus|vs\.?|difference\s+between|differ)\b", re.I)


def wants_shared(q: str) -> bool:
    """'What files were shared with me?' asks for the files others shared, not for my own recent files."""
    return bool(_SHARED.search(q or "")) and not _CONTENT.search(q or "")


def wants_recent(q: str) -> bool:
    """'What did I work on recently?' asks for my recent files, not a search for the words 'work recently'."""
    if not _RECENT.search(q or "") or _CONTENT.search(q or ""):
        return False
    words, acr = terms(q)
    return not acr and not [w for w in words if w not in _RECENT_FILLER]
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(])")
_EXT_LABEL = {".pdf": "PDF", ".docx": "Word", ".xlsx": "Excel"}


def _ms():
    from backend.connectors import m365_client, ms_oauth

    return m365_client, ms_oauth


def terms(q: str) -> tuple[list[str], list[str]]:
    """(content terms, acronyms) from the question: routing words and filler dropped, acronyms kept as written."""
    acr = [a for a in re.findall(r"\b[A-Z][A-Z0-9]{1,6}\b", q or "") if a.lower() not in {"pdf", "m365", "ms", "i"}]
    words = [w for w in re.findall(r"[a-z0-9][a-z0-9\-_.]{1,}", (q or "").lower()) if w not in _ROUTE and len(w) > 1]
    return list(dict.fromkeys(words)), list(dict.fromkeys(acr))


def _location(url: str) -> str:
    """'LEAP site · ProgrammesCC/L0_LEAP' or 'your OneDrive' from a file's web link (no personal names)."""
    u = re.sub(r"%20", " ", url or "")
    u = re.sub(r"/_layouts/.*$", "/", u)
    if re.search(r"-my\.sharepoint\.[a-z.]+/personal/", u):
        return "OneDrive"
    m = re.search(r"sharepoint\.[a-z.]+/sites/([^/]+)/(?:Shared Documents|[^/]+)/(.*)/[^/]+$", u)
    if m:
        parts = [x for x in (m.group(2) or "").split("/") if x]
        folder = "/".join(parts) if len(parts) <= 2 else "…/" + "/".join(parts[-2:])      # whole folder names, never cut mid-word
        return f"{m.group(1)} site · {folder}" if folder else f"{m.group(1)} site"
    m = re.search(r"sharepoint\.[a-z.]+/sites/([^/]+)", u)
    return f"{m.group(1)} site" if m else "SharePoint"


def _readable(name: str) -> bool:
    m365, _ = _ms()
    return Path(name or "").suffix.lower() in (m365.TEXT_EXT | m365.DOC_EXT)


def _score(f: dict[str, Any], words: list[str], acr: list[str], rank: int, want_pdf: bool) -> float:
    name = (f.get("name") or "").lower()
    stem = re.sub(r"[_\-.]+", " ", name)
    s = sum(3 for w in words if w in stem) + sum(4 for a in acr if re.search(rf"(?<![a-z]){a.lower()}(?![a-z])", stem))
    s += sum(1 for w in words if w in (f.get("summary") or "").lower())
    s += 1.0 / (1 + rank)
    if want_pdf and name.endswith(".pdf"):
        s += 1
    return s


def _search(actor_id: str, words: list[str], acr: list[str], want_pdf: bool) -> list[dict[str, Any]]:
    m365, _ = _ms()
    queries = []
    if words or acr:
        queries.append(" ".join(dict.fromkeys(acr + [w for w in words if w.upper() not in acr])))
    queries += acr
    queries += [w for w in words if len(w) >= 4][:2] if len(words) > 1 else []
    if not queries:
        queries.append("*")
    queries = [q + (" filetype:pdf" if want_pdf else "") for q in dict.fromkeys(queries)][:4]
    found: dict[str, dict[str, Any]] = {}
    for qi, q in enumerate(queries):
        for i, h in enumerate(m365.search_files(actor_id, q, 15)):
            if h.get("is_folder") or not h.get("cite") or not Path(h.get("name") or "").suffix:
                continue
            h = {**h, "rank": min(found.get(h["cite"], {}).get("rank", 99), qi * 15 + i)}
            found[h["cite"]] = h
    return list(found.values())


def _searched(actor_id: str) -> list[str]:
    m365, _ = _ms()
    try:
        sites = [s.get("name") or s.get("displayName") or "" for s in m365.list_sites(actor_id, "")]
    except Exception:
        sites = []
    names = [s for s in dict.fromkeys(sites) if s][:8]
    return ["SharePoint sites: " + ", ".join(names) if names else "SharePoint sites you can open", "your OneDrive"]


_WEAK = {"plan", "plans", "report", "reports", "spec", "specs", "sheet", "note", "notes", "draft", "final", "v1", "v2", "rev"}


def name_hits(f: dict[str, Any], words: list[str], acr: list[str]) -> int:
    stem = re.sub(r"[_\-.]+", " ", (f.get("name") or "").lower())
    acr_low = {x.lower() for x in acr}
    tail = lambda w: "" if len(w) >= 4 else r"(?![a-z0-9])"  # noqa: E731  (short words / acronyms: whole word only)
    return sum(1 for w in words if w not in _WEAK and w not in acr_low and re.search(rf"(?<![a-z0-9]){re.escape(w)}{tail(w)}", stem)) + \
        sum(1 for a in acr if re.search(rf"(?<![a-z0-9]){a.lower()}(?![a-z])", stem))


def coverage(passages: list[dict[str, str]], focus: list[str]) -> float:
    """Share of the question's distinctive words that appear anywhere in the document."""
    strong = [t for t in focus if t not in _WEAK] or focus
    text = " ".join(p.get("text") or "" for p in passages).lower()
    return sum(1 for t in strong if t in text) / len(strong) if strong else 1.0


def _passages(f: dict[str, Any], actor_id: str) -> list[dict[str, str]]:
    m365, _ = _ms()
    out = []
    for p in m365.item_text(actor_id, f["drive_id"], f["id"]):
        t = _CTRL.sub(" • ", str(p.get("text") or ""))          # PDF bullet glyphs come out as control characters
        out.append({**p, "text": t.replace("ﬁ", "fi").replace("ﬂ", "fl")})
    return out


_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _pick(passages: list[dict[str, str]], focus: list[str], n: int = 5) -> list[tuple[int, dict[str, str], str]]:
    from backend.aios.workflows import _sentence_score

    out, unmatched = [], []
    for pi, p in enumerate(passages):
        heading = str(p.get("section", ""))
        for si, s in enumerate(_SENT.split(re.sub(r"\s+", " ", p.get("text") or "").strip())):
            if len(s) < 30 and re.match(r"^(?:\d+(?:\.\d+)*\s+)?[A-Z][\w ,&/-]{1,40}\.?$", s.strip()):
                heading = s.strip().rstrip(".")                    # "2 Thermal." titles the sentences under it
                continue
            if not 30 <= len(s) <= 420:
                continue
            s = "; ".join(dict.fromkeys(x.strip() for x in s.split(";") if x.strip()))
            if SUSPICIOUS.search(s):                               # text that addresses the assistant is never quoted
                continue
            if is_noise(s):                                        # contents-page leaders, flattened tables: not quotable
                continue
            low = (heading + " " + s).lower()                      # a sentence is about its section's subject too
            hits = sum(1 for t in focus if t in low)
            base = _sentence_score(s, pi, len(passages), heading)
            if focus and not hits:
                unmatched.append(((pi, si), p, s, heading))
                continue
            score = 3 * hits + base
            if score > 0:
                out.append((score, (pi, si), p, s))
    if focus and not out and unmatched:
        # no sentence uses the question's words: rank by meaning (ml.rerank) and keep only clear matches
        from backend.aios.ml import rerank

        ranked = rerank.rerank(" ".join(focus), [f"{h}. {s}" for _pos, _p, s, h in unmatched], top_k=n)
        out = [(sc, unmatched[i][0], unmatched[i][1], unmatched[i][2]) for i, sc in ranked if sc >= 1.5]
    top = sorted(out, key=lambda x: (-x[0], x[1]))[:n]
    return [(pos[0], p, s) for _sc, pos, p, s in sorted(top, key=lambda x: x[1])]      # in reading order


def _best_document(q: str, cands: list[tuple], clearly_named: Any) -> tuple[tuple, dict[str, Any]]:
    """Several documents could answer: the one whose passages answer the question best, by meaning (the local
    cross-encoder / reranker in ml.rerank over every candidate's passages at once), not the first that matched words."""
    if len(cands) == 1 or (clearly_named is not None and cands[0][0] is clearly_named):
        return cands[0], {"candidates": [c[0].get("name") for c in cands], "by": "only or named document"}
    from backend.aios.ml import rerank

    rows = [(k, f"{c[0].get('name', '')}: {sent}") for k, c in enumerate(cands) for _pi, _p, sent in (c[2] or [])[:6]]
    if not rows:
        return cands[0], {"candidates": [c[0].get("name") for c in cands], "by": "search order"}
    best: dict[int, list[float]] = {}
    for idx, score in rerank.rerank(q, [t for _, t in rows]):
        best.setdefault(rows[idx][0], []).append(score)
    def doc_score(k: int) -> float:
        sc = sorted(best.get(k, [0.0]), reverse=True)
        return sc[0] + 0.5 * (sum(sc[1:3]) / 2 if len(sc) > 1 else 0.0) + (0.5 if cands[k][3] else 0.0)
    k = max(range(len(cands)), key=lambda i: (doc_score(i), -i))
    return cands[k], {"candidates": [c[0].get("name") for c in cands], "scores": [round(doc_score(i), 3) for i in range(len(cands))],
                      "by": rerank.model().name}


def sharepoint_ask(ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Find the SharePoint / OneDrive document a question is about, read it now, answer from its text with citations."""
    from backend.aios.workflows import Skipped, _has_cap, _require_ms

    _require_ms(ctx.actor_id)
    if not _has_cap(ctx.actor_id, "files"):
        raise Skipped("Not available with your current Microsoft sign-in: SharePoint and OneDrive files "
                      "(needs the Microsoft permission Files.Read.All or Sites.Read.All).")
    q = str(args.get("question") or args.get("query") or "").strip()
    words, acr = terms(q)
    want_pdf = bool(re.search(r"\bpdfs?\b", q, re.I))
    list_mode = bool(args.get("list")) or bool(_LIST.search(q))
    base = {"question": q, "query": " ".join(acr + [w for w in words if w.upper() not in acr]), "list": list_mode}

    if not args.get("cite") and wants_shared(q):
        m365, _ = _ms()
        rows = [f for f in m365.shared_with_me(ctx.actor_id) if not f.get("is_folder")]
        rows.sort(key=lambda f: f.get("shared_at") or f.get("modified") or "", reverse=True)
        for f in rows:
            f["location"] = _location(f.get("web_url") or "")
            f.setdefault("cite", f"m365:{f.get('drive_id')}:{f.get('id')}")
        shown = [{k: f.get(k) for k in ("name", "web_url", "cite", "location", "modified", "shared_by", "shared_at")} for f in rows[:10]]
        append_audit(ctx.principal.audit_id, "aios", "read:sharepoint_ask", "onedrive:shared", "ALLOW", f"{len(rows)} shared file(s)")
        return {**base, "query": "", "shared": True, "status": "listed" if rows else "not_found", "files": shown,
                "total": len(rows), "searched": [] if rows else ["files shared with you"]}
    if not args.get("cite") and wants_recent(q):
        m365, _ = _ms()
        rows = [f for f in m365.recent_files(ctx.actor_id, top=25) if not f.get("is_folder")]
        rows.sort(key=lambda f: f.get("modified") or "", reverse=True)
        for f in rows:
            f["location"] = _location(f.get("web_url") or "")
            f.setdefault("cite", f"m365:{f.get('drive_id')}:{f.get('id')}")
        shown = [{k: f.get(k) for k in ("name", "web_url", "cite", "location", "modified")} for f in rows[:10]]
        append_audit(ctx.principal.audit_id, "aios", "read:sharepoint_ask", "onedrive:recent", "ALLOW", f"{len(rows)} recent file(s)")
        return {**base, "query": "", "recent": True, "status": "listed" if rows else "not_found", "files": shown,
                "total": len(rows), "searched": [] if rows else ["your recent files"]}
    if str(args.get("cite") or "").startswith("m365:"):           # a follow-up on the document already open
        _, d, i = str(args["cite"]).split(":", 2)
        m365, _ = _ms()
        meta = m365.item_metadata(ctx.actor_id, d, i)
        files = [{**meta, "drive_id": d, "id": i, "cite": args["cite"]}]
    else:
        files = _search(ctx.actor_id, words, acr, want_pdf)
        files.sort(key=lambda f: -_score(f, words, acr, f.get("rank", 99), want_pdf))
        if want_pdf:
            files = [f for f in files if (f.get("name") or "").lower().endswith(".pdf")] or files
    for f in files:
        f["location"] = _location(f.get("web_url") or "")
    if not files:
        searched = _searched(ctx.actor_id)
        append_audit(ctx.principal.audit_id, "aios", "read:sharepoint_ask", "m365:search", "ALLOW", "no matching file")
        return {**base, "status": "not_found", "files": [], "searched": searched}
    shown = [{k: f.get(k) for k in ("name", "web_url", "cite", "location", "modified")} for f in files[:10]]
    if _META.search(q) and not args.get("cite_only"):
        # "who last edited the test plan?": the file's own details, not its text
        named = sorted((f for f in files if name_hits(f, words, acr)), key=lambda f: -name_hits(f, words, acr)) or files
        f = named[0]
        m365, _ = _ms()
        try:
            meta = m365.item_metadata(ctx.actor_id, f["drive_id"], f["id"]) if f.get("drive_id") and f.get("id") else f
        except Exception:
            meta = f
        append_audit(ctx.principal.audit_id, "aios", "read:sharepoint_ask", f.get("cite") or "m365:item", "ALLOW", "file details")
        keep = ("name", "web_url", "cite", "modified", "modified_by", "created", "created_by", "size", "shared_by", "shared_at")
        return {**base, "status": "details", "file": {**{k: meta.get(k) or f.get(k) for k in keep}, "location": f["location"]},
                "files": shown[1:4]}
    if _COMPARE.search(q) and not args.get("cite"):
        named = sorted((f for f in files if name_hits(f, words, acr)), key=lambda f: -name_hits(f, words, acr))
        pair = [f for f in named if _readable(f.get("name") or "")][:2]
        if len(pair) == 2:                       # "compare A and B": read both, side by side, each cited
            name_words = {w for w in words for f in pair if name_hits(f, [w], [])}
            topic = " ".join(w for w in words if w not in name_words and w not in ("compare", "comparison", "versus", "difference"))
            parts, offset = [], 0
            for f in pair:
                part = sharepoint_ask(ctx, {"question": q, "cite": f["cite"], "focus": topic or q, "cite_only": True})
                if part.get("status") == "answered":
                    for c in part.get("citations") or []:
                        c.n += offset
                    for pt in part.get("points") or []:
                        pt["n"] += offset
                    offset += len(part.get("points") or [])
                parts.append(part)
            return {**base, "status": "compared", "parts": parts, "topic": topic, "files": []}
    if list_mode:
        append_audit(ctx.principal.audit_id, "aios", "read:sharepoint_ask", "m365:search", "ALLOW", f"{len(files)} file(s) listed")
        return {**base, "status": "listed", "files": shown, "total": len(files)}

    # read the best matches now (on demand, whether or not the file was ever synced into the local index)
    by_name = sorted((f for f in files if name_hits(f, words, acr)),
                     key=lambda f: -name_hits(f, words, acr))             # the closest name first, then search order
    name_words = {w for w in words for f in by_name[:1] if name_hits(f, [w], [])}
    focus = [w for w in words if w not in name_words and w.upper() not in acr]
    if args.get("focus"):
        focus = terms(str(args["focus"]))[0] or focus
    bare = len(re.findall(r"[\w'-]+", q)) <= 2                    # just a name or a word, no question about it
    if not by_name and (not focus or bare) and not args.get("cite"):
        # a bare name that no file title carries ("COS"): show the candidates instead of guessing one
        append_audit(ctx.principal.audit_id, "aios", "read:sharepoint_ask", "m365:search", "ALLOW", f"{len(files)} candidate(s)")
        return {**base, "status": "listed", "ambiguous": True, "files": shown, "total": len(files)}
    order = by_name + [f for f in files if f not in by_name] if by_name else files
    # The file the question clearly names answers, even when it doesn't mention the topic words: a closer topic match
    # in another file must not take over (a specialist beats a generalist).
    top_hits = [name_hits(f, words, acr) for f in by_name[:2]]
    clearly_named = by_name[0] if by_name and top_hits[0] >= 2 and (len(top_hits) == 1 or top_hits[0] > top_hits[1]) else None
    unreadable, read, cands = [], None, []
    for f in [f for f in order if _readable(f.get("name") or "")][:4] or order[:1]:
        try:
            passages = _passages(f, ctx.actor_id)
        except Exception as e:                                    # unsupported type, too large, access changed
            unreadable.append({"name": f["name"], "why": str(e)[:160]})
            continue
        if not any((p.get("text") or "").strip() for p in passages):
            unreadable.append({"name": f["name"], "why": "no readable text in it (it may be a scanned image)"})
            continue
        named = f in by_name or bool(args.get("cite"))
        if focus and not named and coverage(passages, focus) < 0.6:
            continue                                              # mentions a word or two in passing: not the document asked about
        picks = _pick(passages, focus) if focus else _pick(passages, [])
        if focus and not picks:
            if named and read is None:
                read = (f, passages, _pick(passages, []), False)  # the named file, though it doesn't mention the topic
                if f is clearly_named:
                    break
            continue
        cands.append((f, passages, picks, bool(focus)))
        if f is clearly_named or args.get("cite"):
            break                                                 # the file the question names, or the one already open
    chosen_by: dict[str, Any] = {}
    if cands:
        read, chosen_by = _best_document(q, cands, clearly_named)
    if read is None and not unreadable:
        searched = _searched(ctx.actor_id)
        append_audit(ctx.principal.audit_id, "aios", "read:sharepoint_ask", "m365:read", "ALLOW", "no file covers the question")
        return {**base, "status": "not_found", "files": [], "nearest": shown[:3], "searched": searched}
    if read is None:
        append_audit(ctx.principal.audit_id, "aios", "read:sharepoint_ask", "m365:read", "ALLOW", "found, unreadable")
        return {**base, "status": "unreadable", "files": shown, "unreadable": unreadable}
    f, passages, picks, matched = read
    scanned = untrusted.scan("\n".join(p.get("text") or "" for p in passages), f"sharepoint:{f['name']}")
    cits = [Citation(n=i + 1, cite=f["cite"], title=f["name"], revision="", section=str(p.get("section") or ""), quote=s,
                     url=f.get("web_url") or "", release_status="released", data_class="general")
            for i, (_pi, p, s) in enumerate(picks)]
    v = citations.validate("\n".join(f"- {c.quote} [{c.n}]" for c in cits), cits, {f["cite"]: passages}, require_released=False)
    append_audit(ctx.principal.audit_id, "aios", "read:sharepoint_ask", f["cite"], "ALLOW",
                 f"read {len(passages)} passage(s); {len(v.valid)} citation(s) validated")
    return {**base, "status": "answered", "chosen_by": chosen_by, "document": {"name": f["name"], "web_url": f.get("web_url") or "", "cite": f["cite"],
                                                       "location": f["location"], "type": _EXT_LABEL.get(Path(f["name"]).suffix.lower(), "")},
            "matched": matched, "focus": focus, "points": [{"n": c.n, "text": c.quote, "section": c.section} for c in v.valid],
            "citations": v.valid, "dropped_citations": v.dropped, "files": shown[1:5], "unreadable": unreadable,
            "quarantine_note": untrusted.quarantine_note([scanned])}
