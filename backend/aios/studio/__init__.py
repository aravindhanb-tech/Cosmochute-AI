"""Collaborative Studio: versioned Docs, Slides, Web previews and Dashboards built from what a person's live tools
returned this session, then edited together (by chat or directly in the Studio pane) one versioned patch at a time.

  * Each artifact belongs to the signed-in person who made it; nobody else can read, edit or export it.
  * Content is built only from real tool results (entity references and their fields), never invented rows.
  * Every edit is a JSON-Patch (RFC 6902 subset) on the previous version, with a diff kept per version.
  * Web previews are rendered from structured blocks with escaping, never from model-written HTML.
Storage: state/studio.db (SQLite) locally.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import html
import io
import json
import re
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any

TYPES = ("docs", "slides", "dashboard", "web")
_LOCK = threading.Lock()
_SCHEMA = """
create table if not exists studio_artifacts (
  artifact_id text primary key, owner_audit_id text not null, type text not null, title text not null,
  current_version integer not null, grounding_json text not null, steps_json text not null default '[]',
  created_at text not null, updated_at text not null);
create index if not exists studio_owner on studio_artifacts(owner_audit_id, updated_at);
create table if not exists studio_versions (
  artifact_id text not null, version integer not null, spec_json text not null, ops_json text not null,
  author text not null, note text not null, created_at text not null, primary key (artifact_id, version));
"""


class StudioError(ValueError):
    """Safe to show."""


def _now() -> str:
    from backend.core.store import now

    return now()


def _db() -> sqlite3.Connection:
    from backend.core import store

    p = Path(store.STATE_DIR) / "studio.db"
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p, timeout=10)
    c.row_factory = sqlite3.Row
    c.executescript(_SCHEMA)
    return c


def _owner(principal: Any) -> str:
    a = getattr(principal, "audit_id", "") or ""
    if not a:
        raise PermissionError("Sign in to use Studio.")
    return a


# ---------------------------------------------------------------- JSON patch + diff


def _parts(path: str) -> list[str]:
    if not path.startswith("/"):
        raise StudioError("Bad change path.")
    return [p.replace("~1", "/").replace("~0", "~") for p in path[1:].split("/")] if path != "/" else []


def _walk(doc: Any, parts: list[str]) -> tuple[Any, str]:
    cur = doc
    for p in parts[:-1]:
        cur = cur[int(p)] if isinstance(cur, list) else cur[p]
    return cur, parts[-1]


def apply_patch(spec: dict[str, Any], ops: list[dict[str, Any]]) -> dict[str, Any]:
    out = copy.deepcopy(spec)
    try:
        for op in ops:
            parts = _parts(op["path"])
            if not parts:
                raise StudioError("Can't replace the whole artifact in one change.")
            parent, key = _walk(out, parts)
            kind = op["op"]
            if kind == "move":
                fp, fk = _walk(out, _parts(op["from"]))
                val = fp.pop(int(fk)) if isinstance(fp, list) else fp.pop(fk)
                parent, key = _walk(out, parts)
                kind, op = "add", {**op, "value": val}
            if isinstance(parent, list):
                idx = len(parent) if key == "-" else int(key)
                if kind == "add":
                    if not 0 <= idx <= len(parent):
                        raise StudioError("That position doesn't exist.")
                    parent.insert(idx, copy.deepcopy(op["value"]))
                elif kind == "remove":
                    parent.pop(idx)
                elif kind == "replace":
                    parent[idx] = copy.deepcopy(op["value"])
            else:
                if kind in ("add", "replace"):
                    if kind == "replace" and key not in parent:
                        raise StudioError("That part doesn't exist.")
                    parent[key] = copy.deepcopy(op["value"])
                elif kind == "remove":
                    parent.pop(key)
    except StudioError:
        raise
    except (KeyError, IndexError, ValueError, TypeError) as e:
        raise StudioError("That change doesn't fit this version of the artifact.") from e
    return out


def diff(a: Any, b: Any, path: str = "") -> list[dict[str, Any]]:
    """Minimal patch turning a into b (lists compared by position)."""
    if type(a) is not type(b):
        return [{"op": "replace", "path": path or "/", "value": b}]
    if isinstance(a, dict):
        ops = []
        for k in a:
            p = f"{path}/{k.replace('~', '~0').replace('/', '~1')}"
            ops += diff(a[k], b[k], p) if k in b else [{"op": "remove", "path": p}]
        ops += [{"op": "add", "path": f"{path}/{k.replace('~', '~0').replace('/', '~1')}", "value": b[k]} for k in b if k not in a]
        return ops
    if isinstance(a, list):
        ops = []
        for i in range(min(len(a), len(b))):
            ops += diff(a[i], b[i], f"{path}/{i}")
        ops += [{"op": "add", "path": f"{path}/{i}", "value": b[i]} for i in range(len(a), len(b))]
        ops += [{"op": "remove", "path": f"{path}/{i}"} for i in range(len(a) - 1, len(b) - 1, -1)]
        return ops
    return [] if a == b else [{"op": "replace", "path": path or "/", "value": b}]


def validate(kind: str, spec: dict[str, Any]) -> None:
    """Structure checks after every edit, so a patch can't leave a broken artifact."""
    if kind not in TYPES or not isinstance(spec, dict) or not str(spec.get("title") or "").strip():
        raise StudioError("An artifact needs a title.")
    need = {"docs": "sections", "slides": "slides", "dashboard": "tiles", "web": "blocks"}[kind]
    if not isinstance(spec.get(need), list):
        raise StudioError(f"A {kind} artifact needs its {need}.")
    if kind == "slides" and any(not isinstance(s, dict) or not isinstance(s.get("bullets", []), list) for s in spec["slides"]):
        raise StudioError("Each slide needs a title and bullet points.")
    if kind == "dashboard":
        t = spec.get("table") or {}
        if t and any(len(r) != len(t.get("columns") or []) for r in t.get("rows") or []):
            raise StudioError("Every table row needs one value per column.")
    if kind == "web" and any(b.get("kind") not in ("heading", "text", "list", "table") for b in spec["blocks"]):
        raise StudioError("Web previews are made of headings, text, lists and tables.")
    if len(json.dumps(spec)) > 400_000:
        raise StudioError("This artifact is too large.")


# ---------------------------------------------------------------- grounded composition

_LABEL = {"meeting": "Meeting", "thread": "Teams chat", "group": "Teams group", "person": "Person", "pr": "Pull request",
          "issue": "Issue", "run": "CI run", "mr": "Merge request", "pipeline": "Pipeline", "waypoint": "Requirement",
          "cr": "Change request", "project": "Project", "document": "Document"}
_DETAIL = ("state", "start", "revision", "project", "repo", "last_from", "provider")


def rows_from(calls: list[tuple[str, dict[str, Any], Any]]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Grounded rows from tool results, plus where each came from."""
    from backend.aios import session_state

    rows, seen, grounding = [], set(), []
    for tool, _a, result in calls or []:
        for e in session_state.entities_from(tool, result):
            key = (e["kind"], e["ref"])
            if key in seen or not e.get("title"):
                continue
            seen.add(key)
            detail = next((str(e[k]) for k in _DETAIL if e.get(k)), "")
            rows.append({"type": _LABEL.get(e["kind"], e["kind"].title()), "title": e["title"], "ref": e["ref"], "detail": detail,
                         "source": tool.split(".")[0], "url": str(e.get("url") or "")})
            grounding.append({"tool": tool, "ref": e["ref"], "kind": e["kind"]})
    return rows, grounding


def rows_from_entities(entities: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Rows from what this conversation already read (session entities: references and fields, no bodies)."""
    rows, seen, grounding = [], set(), []
    for e in entities or []:
        if not isinstance(e, dict) or not e.get("title") or (e.get("kind"), e.get("ref")) in seen:
            continue
        seen.add((e.get("kind"), e.get("ref")))
        detail = next((str(e[k]) for k in _DETAIL if e.get(k)), "")
        src = str(e.get("provider") or e.get("source") or {"meeting": "calendar", "thread": "teams", "group": "teams", "person": "teams",
                                                           "document": "documents", "waypoint": "waypoint", "cr": "waypoint"}.get(e.get("kind"), "app"))
        rows.append({"type": _LABEL.get(e.get("kind", ""), str(e.get("kind", "")).title()), "title": e["title"], "ref": str(e.get("ref", "")),
                     "detail": detail, "source": src, "url": str(e.get("url") or "")})
        grounding.append({"tool": "session", "ref": str(e.get("ref", "")), "kind": str(e.get("kind", ""))})
    return rows, grounding


def compose(kind: str, title: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    if kind not in TYPES:
        raise StudioError("Studio makes docs, slides, dashboards and web previews.")
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(r["type"], []).append(r)
    line = lambda r: r["title"] + (f" ({r['detail']})" if r["detail"] else "")  # noqa: E731
    if kind == "docs":
        secs = [{"heading": "Overview", "body": f"{len(rows)} items from {', '.join(sorted({r['source'] for r in rows})) or 'no source'}."}]
        secs += [{"heading": f"{g}s" if not g.endswith("s") else g, "body": "\n".join("- " + line(r) for r in rs)} for g, rs in groups.items()]
        spec = {"title": title, "sections": secs}
    elif kind == "slides":
        slides = [{"title": title, "bullets": [f"{len(rs)} × {g}" for g, rs in groups.items()]}]
        for g, rs in groups.items():
            for i in range(0, len(rs), 6):
                slides.append({"title": g + ("s" if not g.endswith("s") else "") + (f" ({i // 6 + 1})" if len(rs) > 6 else ""),
                               "bullets": [line(r) for r in rs[i:i + 6]]})
        spec = {"title": title, "slides": slides}
    elif kind == "dashboard":
        tiles = [{"label": "Total", "value": len(rows)}] + [{"label": g, "value": len(rs)} for g, rs in groups.items()]
        states: dict[str, int] = {}
        for r in rows:
            if r["detail"] in ("open", "closed", "merged", "opened", "success", "failed", "running"):
                states[r["detail"]] = states.get(r["detail"], 0) + 1
        tiles += [{"label": s.title(), "value": n} for s, n in states.items()]
        spec = {"title": title, "tiles": tiles, "table": {"columns": ["Item", "Type", "Detail", "Source"],
                                                          "rows": [[r["title"], r["type"], r["detail"], r["source"]] for r in rows]}}
    else:
        blocks = [{"kind": "heading", "text": title}, {"kind": "text", "text": f"{len(rows)} items, live from your connected apps."}]
        for g, rs in groups.items():
            blocks += [{"kind": "heading", "text": g + ("s" if not g.endswith("s") else "")},
                       {"kind": "list", "items": [line(r) for r in rs]}]
        spec = {"title": title, "blocks": blocks}
    validate(kind, spec)
    return spec


# ---------------------------------------------------------------- store


def _row(c: sqlite3.Connection, aid: str, owner: str) -> sqlite3.Row:
    r = c.execute("select * from studio_artifacts where artifact_id = ?", (aid,)).fetchone()
    if not r or r["owner_audit_id"] != owner:
        raise StudioError("Unknown Studio artifact.")        # someone else's looks the same as missing
    return r


def _public(r: sqlite3.Row, v: sqlite3.Row, versions: list[dict[str, Any]]) -> dict[str, Any]:
    return {"artifact_id": r["artifact_id"], "type": r["type"], "title": r["title"], "version": v["version"],
            "current_version": r["current_version"], "spec": json.loads(v["spec_json"]), "changes": json.loads(v["ops_json"]),
            "author": v["author"], "note": v["note"], "grounding": json.loads(r["grounding_json"]), "versions": versions,
            "updated_at": r["updated_at"]}


def create(principal: Any, kind: str, title: str, spec: dict[str, Any], grounding: list[dict[str, str]] | None = None,
           steps: list[dict[str, Any]] | None = None, note: str = "Created") -> dict[str, Any]:
    owner = _owner(principal)
    validate(kind, spec)
    aid = "ST-" + uuid.uuid4().hex[:16]
    now = _now()
    with _LOCK, _db() as c:
        c.execute("insert into studio_artifacts values (?,?,?,?,?,?,?,?,?)",
                  (aid, owner, kind, spec["title"][:160], 1, json.dumps(grounding or []), json.dumps(steps or []), now, now))
        c.execute("insert into studio_versions values (?,?,?,?,?,?,?)", (aid, 1, json.dumps(spec), "[]", "cosmo", note, now))
    return get(principal, aid)


def get(principal: Any, aid: str, version: int | None = None) -> dict[str, Any]:
    owner = _owner(principal)
    with _db() as c:
        r = _row(c, aid, owner)
        v = c.execute("select * from studio_versions where artifact_id = ? and version = ?", (aid, version or r["current_version"])).fetchone()
        if not v:
            raise StudioError("That version doesn't exist.")
        vs = [{"version": x["version"], "author": x["author"], "note": x["note"], "created_at": x["created_at"]}
              for x in c.execute("select version, author, note, created_at from studio_versions where artifact_id = ? order by version", (aid,))]
    return _public(r, v, vs)


def steps_of(principal: Any, aid: str) -> list[dict[str, Any]]:
    with _db() as c:
        return json.loads(_row(c, aid, _owner(principal))["steps_json"])


def mine(principal: Any, limit: int = 20) -> list[dict[str, Any]]:
    owner = _owner(principal)
    with _db() as c:
        return [dict(r) for r in c.execute("select artifact_id, type, title, current_version, updated_at from studio_artifacts "
                                           "where owner_audit_id = ? order by updated_at desc limit ?", (owner, limit))]


def patch(principal: Any, aid: str, ops: list[dict[str, Any]], *, base_version: int | None = None, author: str = "human",
          note: str = "", grounding: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """New version = previous version + ops. Refuses if someone saved a newer version first."""
    owner = _owner(principal)
    if not ops:
        raise StudioError("Nothing to change.")
    with _LOCK, _db() as c:
        r = _row(c, aid, owner)
        cur = r["current_version"]
        if base_version and base_version != cur:
            raise StudioError(f"This artifact changed since version {base_version}; reopen version {cur} and try again.")
        before = json.loads(c.execute("select spec_json from studio_versions where artifact_id = ? and version = ?", (aid, cur)).fetchone()[0])
        after = apply_patch(before, ops)
        validate(r["type"], after)
        changes = diff(before, after)
        if not changes:
            raise StudioError("Nothing to change.")
        now = _now()
        c.execute("insert into studio_versions values (?,?,?,?,?,?,?)",
                  (aid, cur + 1, json.dumps(after), json.dumps(changes), author, (note or f"{len(changes)} change(s)")[:200], now))
        c.execute("update studio_artifacts set current_version = ?, title = ?, updated_at = ?, grounding_json = ? where artifact_id = ?",
                  (cur + 1, after["title"][:160], now, json.dumps(grounding) if grounding is not None else r["grounding_json"], aid))
    out = get(principal, aid)
    _notify_edit(principal, out, before, after, author)
    return out


_EDIT_LISTENERS: list[Any] = []


def on_edit(fn: Any) -> None:
    """Register a listener for artifact edits (the improvement loop uses this)."""
    if fn not in _EDIT_LISTENERS:
        _EDIT_LISTENERS.append(fn)


def _notify_edit(principal: Any, art: dict[str, Any], before: dict[str, Any], after: dict[str, Any], author: str) -> None:
    import logging

    try:
        from backend.aios.improvement import fast_loop  # noqa: F401  (registers the learning listener)
    except Exception:
        logging.getLogger("cosmo.studio").exception("improvement loop unavailable")
    for fn in list(_EDIT_LISTENERS):
        try:
            fn(principal, art, before, after, author)
        except Exception:
            logging.getLogger("cosmo.studio").exception("studio edit listener failed")


def version_diff(principal: Any, aid: str, a: int, b: int) -> list[dict[str, Any]]:
    return diff(get(principal, aid, a)["spec"], get(principal, aid, b)["spec"])


# ---------------------------------------------------------------- chat edits

_ITEMS = {"docs": ("sections", "section"), "slides": ("slides", "slide"), "dashboard": ("tiles", "tile"), "web": ("blocks", "block")}
_NUM = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1}


def ops_from_text(art: dict[str, Any], text: str) -> list[dict[str, Any]]:
    """Plain-language edits: retitle, remove/move an item, add a section/slide with given text."""
    kind, spec = art["type"], art["spec"]
    key, noun = _ITEMS[kind]
    t = (text or "").strip()
    m = re.search(r"\b(?:rename|retitle|change\s+the\s+title)\b.*?\bto\s+[\"']?(.+?)[\"']?\s*$", t, re.I) or \
        re.search(r"\btitle\s+(?:it|this)\s+[\"']?(.+?)[\"']?\s*$", t, re.I)
    if m:
        return [{"op": "replace", "path": "/title", "value": m.group(1).strip()[:160]}]
    m = re.search(rf"\b(?:remove|delete|drop)\s+(?:the\s+)?(?:(\d+)(?:st|nd|rd|th)?|(first|second|third|fourth|fifth|last))\s+{noun}\b", t, re.I) or \
        re.search(rf"\b(?:remove|delete|drop)\s+{noun}\s+(\d+)\b", t, re.I)
    if m:
        n = int(m.group(1)) if m.group(1) and m.group(1).isdigit() else _NUM[(m.group(2) if m.lastindex and m.lastindex > 1 else m.group(1)).lower()]
        idx = len(spec[key]) - 1 if n == -1 else n - 1
        if not 0 <= idx < len(spec[key]):
            raise StudioError(f"There's no {noun} {n}.")
        return [{"op": "remove", "path": f"/{key}/{idx}"}]
    m = re.search(rf"\badd\s+(?:a\s+|an\s+)?(?:new\s+)?{noun}\s+(?:about|on|titled|called|for)\s+[\"']?(.+?)[\"']?\s*(?:saying|with|:)\s*(.+)$", t, re.I) or \
        re.search(rf"\badd\s+(?:a\s+|an\s+)?(?:new\s+)?{noun}\s+(?:about|on|titled|called|for)\s+[\"']?(.+?)[\"']?\s*$", t, re.I)
    if m:
        head, body = m.group(1).strip()[:120], (m.group(2).strip() if m.lastindex and m.lastindex >= 2 else "")
        item = {"docs": {"heading": head, "body": body}, "slides": {"title": head, "bullets": [b.strip() for b in re.split(r";|\s\|\s", body) if b.strip()]},
                "dashboard": {"label": head, "value": body}, "web": {"kind": "text", "text": f"{head}: {body}" if body else head}}[kind]
        return [{"op": "add", "path": f"/{key}/-", "value": item}]
    return []


# ---------------------------------------------------------------- export


def export(principal: Any, aid: str, fmt: str, version: int | None = None) -> tuple[str, str, bytes]:
    art = get(principal, aid, version)
    spec, kind = art["spec"], art["type"]
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", spec["title"]).strip("-")[:60] or "artifact"
    if fmt == "json":
        return f"{base}.json", "application/json", json.dumps(spec, indent=2).encode()
    if fmt == "csv":
        if kind != "dashboard":
            raise StudioError("CSV export is for dashboards.")
        buf = io.StringIO()
        w = csv.writer(buf)
        t = spec.get("table") or {}
        w.writerow(t.get("columns") or [])
        for r in t.get("rows") or []:
            w.writerow([("'" + str(x)) if str(x)[:1] in "=+-@" else x for x in r])    # no spreadsheet formulas
        return f"{base}.csv", "text/csv", buf.getvalue().encode()
    if fmt == "md":
        return f"{base}.md", "text/markdown", to_markdown(kind, spec).encode()
    if fmt == "html":
        return f"{base}.html", "text/html", to_html(kind, spec).encode()
    raise StudioError("Export as md, html, csv or json.")


def to_markdown(kind: str, spec: dict[str, Any]) -> str:
    out = [f"# {spec['title']}", ""]
    if kind == "docs":
        for s in spec["sections"]:
            out += [f"## {s.get('heading', '')}", "", str(s.get("body", "")), ""]
    elif kind == "slides":
        for i, s in enumerate(spec["slides"], 1):
            out += [f"## {i}. {s.get('title', '')}", ""] + [f"- {b}" for b in s.get("bullets", [])] + ["", "---", ""]
    elif kind == "dashboard":
        out += [f"- **{t['label']}:** {t['value']}" for t in spec["tiles"]] + [""]
        t = spec.get("table") or {}
        if t.get("columns"):
            out += ["| " + " | ".join(t["columns"]) + " |", "|" + "---|" * len(t["columns"])]
            out += ["| " + " | ".join(str(x).replace("|", "\\|") for x in r) + " |" for r in t.get("rows") or []]
    else:
        for b in spec["blocks"]:
            out += ([f"## {b.get('text', '')}"] if b["kind"] == "heading" else [str(b.get("text", ""))] if b["kind"] == "text"
                    else [f"- {x}" for x in b.get("items", [])] if b["kind"] == "list" else []) + [""]
    return "\n".join(out).strip() + "\n"


def to_html(kind: str, spec: dict[str, Any]) -> str:
    e = lambda s: html.escape(str(s))  # noqa: E731
    body = [f"<h1>{e(spec['title'])}</h1>"]
    if kind == "docs":
        for s in spec["sections"]:
            body.append(f"<h2>{e(s.get('heading', ''))}</h2><p>{e(s.get('body', '')).replace(chr(10), '<br>')}</p>")
    elif kind == "slides":
        for s in spec["slides"]:
            body.append(f"<section class='slide'><h2>{e(s.get('title', ''))}</h2><ul>{''.join(f'<li>{e(b)}</li>' for b in s.get('bullets', []))}</ul></section>")
    elif kind == "dashboard":
        body.append("<div class='tiles'>" + "".join(f"<div class='tile'><b>{e(t['value'])}</b><span>{e(t['label'])}</span></div>" for t in spec["tiles"]) + "</div>")
        t = spec.get("table") or {}
        if t.get("columns"):
            body.append("<table><tr>" + "".join(f"<th>{e(c)}</th>" for c in t["columns"]) + "</tr>" +
                        "".join("<tr>" + "".join(f"<td>{e(x)}</td>" for x in r) + "</tr>" for r in t.get("rows") or []) + "</table>")
    else:
        for b in spec["blocks"]:
            body.append(f"<h2>{e(b.get('text', ''))}</h2>" if b["kind"] == "heading" else f"<p>{e(b.get('text', ''))}</p>" if b["kind"] == "text"
                        else "<ul>" + "".join(f"<li>{e(x)}</li>" for x in b.get("items", [])) + "</ul>" if b["kind"] == "list" else "")
    css = ("body{font-family:system-ui,sans-serif;max-width:880px;margin:32px auto;padding:0 16px;color:#1d1d1f}"
           ".slide{border:1px solid #ddd;border-radius:10px;padding:16px 20px;margin:16px 0}.tiles{display:flex;gap:12px;flex-wrap:wrap}"
           ".tile{border:1px solid #ddd;border-radius:10px;padding:10px 14px;min-width:110px}.tile b{display:block;font-size:22px}"
           "table{border-collapse:collapse;width:100%;margin-top:16px}td,th{border-bottom:1px solid #eee;padding:6px;text-align:left}")
    return (f"<!DOCTYPE html><html><head><meta charset='utf-8'><meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; "
            f"style-src 'unsafe-inline'\"><title>{e(spec['title'])}</title><style>{css}</style></head><body>{''.join(body)}</body></html>")


def content_hash(spec: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:16]
