"""What changed in a specification since Cosmo last read it (Scenario 2, READ, no model).

The document is read fresh with the person's own delegated sign-in (PDFs through Docling, locally; nothing is sent to a
model). Its requirement statements (sentences with shall / must / will, or that carry a requirement id) are compared
with the last version this person's Cosmo saw: added, removed and changed statements come back with their page or
section. The first read of a document records a baseline and reports no changes. Document text is untrusted: it is
compared and quoted, never followed.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import time
from typing import Any

from backend.aios.db import LOCK, conn

_REQ_WORD = re.compile(r"\b(?:shall|must|will\s+be|is\s+required\s+to|are\s+required\s+to)\b", re.I)
_REQ_ID = re.compile(r"\b(?:REQ|SYS|SRS|ICD|CR|CRN)-[A-Z0-9-]*\d+\b|\b[A-Z]{2,5}-[A-Z]{2,5}-\d{1,4}\b")
_SENT = re.compile(r"(?<=[.!?;])\s+(?=[A-Z0-9(])")
_NUM = re.compile(r"[-+]?\d+(?:\.\d+)?\s*(?:%|[a-zA-Zµ°/]{1,6})?")


def _table() -> None:
    with LOCK, conn() as c:
        c.execute("""create table if not exists aios_spec_snapshots (owner text not null, cite text not null, name text,
                     statements text not null, taken_at real not null, primary key (owner, cite))""")
        c.commit()


def statements(passages: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Requirement statements with where they are, keyed by their id or by their opening words."""
    out, seen = [], set()
    for p in passages:
        where = str(p.get("section") or p.get("label") or "")
        body = re.sub(r"\s+", " ", re.sub(r"-\s*\n\s*", "", str(p.get("text") or ""))).strip()
        for s in _SENT.split(body):
            s = s.strip()
            if len(s) < 20 or not (_REQ_WORD.search(s) or _REQ_ID.search(s)):
                continue
            ids = _REQ_ID.findall(s)
            key = ids[0].upper() if ids else re.sub(r"[^a-z ]", "", _NUM.sub("#", s.lower()))[:80].strip()
            if key in seen:
                continue
            seen.add(key)
            out.append({"key": key, "text": s[:600], "where": where, "ids": [i.upper() for i in ids]})
    return out


def compare(old: list[dict[str, str]], new: list[dict[str, str]]) -> dict[str, list[dict[str, Any]]]:
    before = {s["key"]: s for s in old}
    after = {s["key"]: s for s in new}
    changed = []
    for k in after.keys() & before.keys():
        if before[k]["text"] != after[k]["text"]:
            a, b = before[k]["text"], after[k]["text"]
            nums = [x for x in _NUM.findall(b) if x.strip() and x not in _NUM.findall(a)]
            changed.append({**after[k], "before": a, "numbers_changed": nums,
                            "diff": "\n".join(difflib.unified_diff([a], [b], "before", "after", lineterm=""))})
    return {"changed": changed, "added": [after[k] for k in after.keys() - before.keys()],
            "removed": [before[k] for k in before.keys() - after.keys()]}


def spec_changes(ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
    """READ tool sharepoint.spec_changes: {cite: "m365:<drive>:<item>"} -> what changed since the last read."""
    from backend.connectors import m365_client

    cite = str(args.get("cite") or "")
    if not cite.startswith("m365:") or cite.count(":") < 2:
        raise ValueError("Which document? Give its SharePoint / OneDrive reference.")
    _, drive, item = cite.split(":", 2)
    meta = m365_client.item_metadata(ctx.actor_id, drive, item)
    m365_client._TEXT_CACHE.pop(f"{drive}:{item}", None)          # a change notification: read the new version, not a cache
    passages = m365_client.item_text(ctx.actor_id, drive, item)
    now_st = statements(passages)
    owner = ctx.principal.audit_id
    _table()
    with LOCK, conn() as c:
        row = c.execute("select statements from aios_spec_snapshots where owner = ? and cite = ?", (owner, cite)).fetchone()
        c.execute("insert or replace into aios_spec_snapshots values (?,?,?,?,?)",
                  (owner, cite, meta.get("name", ""), json.dumps(now_st), time.time()))
        c.commit()
    doc = {"name": meta.get("name", ""), "web_url": meta.get("web_url") or meta.get("webUrl") or "", "cite": cite,
           "modified": meta.get("modified") or ""}
    if row is None:
        return {"document": doc, "baseline": True, "statements": len(now_st), "changed": [], "added": [], "removed": [],
                "ids": sorted({i for s in now_st for i in s["ids"]})}
    diff = compare(json.loads(row["statements"]), now_st)
    touched = sorted({i for k in ("changed", "added", "removed") for s in diff[k] for i in s.get("ids") or []})
    return {"document": doc, "baseline": False, "statements": len(now_st), **diff, "ids": touched,
            "fingerprint": hashlib.sha256(json.dumps(now_st, sort_keys=True).encode()).hexdigest()[:16]}
