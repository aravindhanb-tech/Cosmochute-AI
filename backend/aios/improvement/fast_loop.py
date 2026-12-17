"""Fast loop: what people do while working with Cosmo sharpens it right away.

Three collaboration events are captured, off the request path (in-process queue in dev; SQS / EventBridge in
production through the same queue adapter Living Memory uses):
  diff_edit          the person edited a staged change before approving it
  studio_edit        the person edited a Studio artifact (doc, slides, dashboard, web preview)
  codemode_recovery  a Code Mode script hit a tool/API failure and then succeeded another way

Where they go:
  * style and formatting preferences -> the person's Living Memory (through consolidator.learn), never anyone else's;
  * reusable multi-step / error-recovery patterns -> candidate playbooks and draft skills with status
    'pending_review'. They are not used by recall and never touch verified procedures or .claude/skills until a person
    explicitly approves them (promote); rejecting keeps them out for good.
Payloads are scrubbed before they are stored. The memory switch applies (off / read_only: nothing is learned).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from pathlib import Path
from typing import Any

from backend.aios.improvement import scrub as scrubber
from backend.aios.improvement import store

log = logging.getLogger("cosmo.improvement")
KINDS = ("diff_edit", "studio_edit", "codemode_recovery")


def _consent() -> str:
    from backend.aios.procedural_memory import store as pm_store

    return pm_store.get_mode()


# ---------------------------------------------------------------- capture


def capture(kind: str, principal: Any, payload: dict[str, Any]) -> str | None:
    """Queue one event for this person. Returns the event id, or None when learning is off or there's no sign-in."""
    if kind not in KINDS:
        raise ValueError(f"unknown event kind {kind}")
    audit = getattr(principal, "audit_id", "") or ""
    if not audit or _consent() != "on":
        return None
    eid = "EV-" + uuid.uuid4().hex[:16]
    job = {"event_id": eid, "kind": kind, "audit_id": audit, "payload": scrubber.scrub(payload)}
    with store.LOCK, store.conn() as c:
        c.execute("insert into improvement_events (event_id, kind, owner_audit_id, payload_json, created_at) values (?,?,?,?,?)",
                  (eid, kind, audit, store.dumps(job["payload"]), store.now()))
    worker().submit(job)
    return eid


_Q: Any = None


def worker() -> Any:
    """Same transport as Living Memory: local async queue in dev, SQS / EventBridge when configured."""
    global _Q
    if _Q is None:
        from backend.aios.memory import consolidator

        q = consolidator.worker()
        _Q = q if not isinstance(q, consolidator.LocalQueue) else consolidator.LocalQueue(handler=process, name="cosmo-improvement")
    return _Q


def lambda_handler(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    """AWS consumer: SQS records or EventBridge events carrying improvement jobs."""
    jobs = [json.loads(r["body"]) for r in event.get("Records") or [] if r.get("body")]
    if not jobs and isinstance(event.get("detail"), dict):
        jobs = [event["detail"]]
    return {"processed": [process(j) for j in jobs if j.get("kind") in KINDS]}


# ---------------------------------------------------------------- distillation


def _words(t: str) -> int:
    return len(re.findall(r"\w+", t or ""))


def text_style(before: str, after: str) -> list[dict[str, Any]]:
    """Style the person showed by how they rewrote a text. Only clear, repeatable signals."""
    out: list[dict[str, Any]] = []
    b, a = str(before or ""), str(after or "")
    if not b.strip() or not a.strip() or b.strip() == a.strip():
        return out
    wb, wa = _words(b), _words(a)
    if wb >= 12 and wa <= wb * 0.6:
        out.append(("style:length", "concise", "Prefers concise wording"))
    elif wb >= 5 and wa >= wb * 1.6:
        out.append(("style:length", "detailed", "Prefers fuller, more detailed wording"))
    bul = lambda t: len(re.findall(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+", t))  # noqa: E731
    if bul(a) >= 2 and bul(b) == 0:
        out.append(("pref:format", "bullet points", "Prefers answers as bullet points"))
    elif bul(b) >= 2 and bul(a) == 0:
        out.append(("pref:format", "paragraphs", "Prefers answers as paragraphs"))
    if re.search(r"[!]{1,}", b) and not re.search(r"!", a):
        out.append(("style:tone", "formal", "Prefers a formal tone"))
    emoji = re.compile(r"[\U0001F300-\U0001FAFF☀-➿]")
    if emoji.search(b) and not emoji.search(a):
        out.append(("style:emoji", "none", "Prefers no emoji"))
    return [{"kind": "style" if k.startswith("style") else "preference", "subject_key": k, "value": v, "statement": s} for k, v, s in out]


def title_style(before: str, after: str, tool: str) -> list[dict[str, Any]]:
    out = []
    m = re.match(r"^\s*(\[[^\]]{1,20}\]|[A-Z][A-Za-z]{1,12}:)\s+", after or "")
    if m and not re.match(re.escape(m.group(1)), (before or "").strip()):
        family = tool.split(".")[0]
        out.append({"kind": "style", "subject_key": f"style:{family}_title_prefix", "value": m.group(1),
                    "statement": f"Starts {family.title()} titles with “{m.group(1)}”"})
    if before and after and before.strip().lower() == after.strip().lower() and before != after:
        case = "Title Case" if after.istitle() else "sentence case" if after[:1].isupper() and after[1:] == after[1:].lower() else ""
        if case:
            out.append({"kind": "style", "subject_key": "style:title_case", "value": case, "statement": f"Writes titles in {case}"})
    return out


def _studio_texts(spec: dict[str, Any]) -> str:
    parts = [str(spec.get("title") or "")]
    for s in spec.get("sections") or []:
        parts.append(str(s.get("body") or ""))
    for s in spec.get("slides") or []:
        parts.append("\n".join(f"- {b}" for b in s.get("bullets") or []))
    for b in spec.get("blocks") or []:
        parts.append(str(b.get("text") or "") + "\n".join(f"- {x}" for x in b.get("items") or []))
    return "\n".join(p for p in parts if p)


def studio_style(kind: str, before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    facts = text_style(_studio_texts({**before, "title": ""}), _studio_texts({**after, "title": ""}))
    if kind == "slides":
        mb = max((len(s.get("bullets") or []) for s in before.get("slides") or []), default=0)
        ma = max((len(s.get("bullets") or []) for s in after.get("slides") or []), default=0)
        if mb >= 5 and 0 < ma <= mb - 2:
            facts.append({"kind": "preference", "subject_key": "pref:slides_max_bullets", "value": str(ma),
                          "statement": f"Keeps slides to at most {ma} bullet points"})
    if kind == "dashboard":
        gone = {t.get("label") for t in before.get("tiles") or []} - {t.get("label") for t in after.get("tiles") or []}
        for label in sorted(x for x in gone if x)[:3]:
            facts.append({"kind": "preference", "subject_key": f"pref:dashboard_hide:{re.sub(r'[^a-z0-9]+', '-', label.lower())}",
                          "value": label, "statement": f"Leaves “{label}” out of dashboards"})
    return facts


def _candidate(pattern: dict[str, Any], owner: str) -> tuple[str, str]:
    """Create or reinforce a pending_review candidate. Returns (candidate_id, outcome)."""
    key = hashlib.sha256(store.dumps({k: pattern[k] for k in ("failed_tool", "error_class", "recovered_tool", "changed_args")}).encode()).hexdigest()[:24]
    now = store.now()
    with store.LOCK, store.conn() as c:
        r = c.execute("select * from improvement_candidates where pattern_key = ?", (key,)).fetchone()
        if r:
            owners = sorted(set(json.loads(r["owners_json"])) | {owner})
            c.execute("update improvement_candidates set evidence_count = evidence_count + 1, owners_json = ?, updated_at = ? "
                      "where candidate_id = ?", (json.dumps(owners), now, r["candidate_id"]))
            return r["candidate_id"], "reinforced"
        cid = "CAND-" + uuid.uuid4().hex[:12]
        title = f"Recover {pattern['failed_tool']} ({pattern['error_class']}) with {pattern['recovered_tool']}"
        body = skill_markdown(cid, pattern)
        c.execute("insert into improvement_candidates (candidate_id, kind, pattern_key, title, body_md, steps_json, status, evidence_count, "
                  "owners_json, created_at, updated_at) values (?,?,?,?,?,?,?,?,?,?,?)",
                  (cid, "error_recovery", key, title, body, store.dumps(pattern["steps"]), "pending_review", 1, json.dumps([owner]), now, now))
    return cid, "created"


def skill_markdown(cid: str, p: dict[str, Any]) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", f"recover {p['failed_tool']} {p['error_class']}".lower()).strip("-")[:60]
    changed = ", ".join(p["changed_args"]) or "the same arguments"
    return "\n".join([
        "---", f"name: {slug}", f"description: When {p['failed_tool']} fails with {p['error_class']}, recover with "
        f"{p['recovered_tool']} ({changed}).", "status: pending_review", f"candidate_id: {cid}", "---", "",
        f"# Recover from {p['failed_tool']} · {p['error_class']}", "",
        "Learned from a Code Mode run that failed and then succeeded. Not active until a reviewer approves it.", "",
        "## Steps", *[f"{i}. `{s['tool']}`" + (f" with {', '.join(s['arg_keys'])}" if s["arg_keys"] else "") + (" (failed)" if s.get("failed") else "")
                      for i, s in enumerate(p["steps"], 1)], "",
        "## Rule", f"If `{p['failed_tool']}` returns {p['error_class']}, call `{p['recovered_tool']}`"
        + (f" changing {changed}." if p["changed_args"] else ".") + " Stop after one recovery attempt.", ""])


def recovery_pattern(calls: list[dict[str, Any]], failures: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The first failure followed by a later successful call: which tool failed, how, and what worked."""
    if not failures:
        return None
    f = failures[0]
    after = [c for c in calls if c.get("seq", 0) > f.get("seq", -1)]
    if not after:
        return None
    ok = next((c for c in after if c["tool"] == f["tool"]), None) or after[0]
    changed = sorted(k for k in set(ok.get("args") or {}) | set(f.get("args") or {}) if (ok.get("args") or {}).get(k) != (f.get("args") or {}).get(k))
    steps = [{"tool": f["tool"], "arg_keys": sorted(f.get("args") or {}), "failed": True}]
    steps += [{"tool": c["tool"], "arg_keys": sorted(c.get("args") or {})} for c in after[:6]]
    return {"failed_tool": f["tool"], "error_class": f.get("error_class") or "error", "recovered_tool": ok["tool"],
            "changed_args": changed, "steps": steps}


def process(job: dict[str, Any]) -> dict[str, Any]:
    """Handle one captured event. Writes only Living Memory (the person's own) and pending_review candidates."""
    from backend.aios.memory import consolidator

    kind, owner, p = job.get("kind"), str(job.get("audit_id") or ""), job.get("payload") or {}
    outcome: dict[str, Any] = {"kind": kind}
    if not owner:
        outcome["skipped"] = "no signed-in person"
    elif kind == "diff_edit":
        facts = []
        for field_name, before in (p.get("before") or {}).items():
            after = (p.get("after") or {}).get(field_name, "")
            facts += title_style(before, after, p.get("tool", "")) if field_name in ("title", "subject") else text_style(before, after)
        outcome["memory"] = consolidator.learn(owner, facts, source=f"diff_edit:{p.get('tool', '')}")
    elif kind == "studio_edit":
        outcome["memory"] = consolidator.learn(owner, studio_style(p.get("type", ""), p.get("before") or {}, p.get("after") or {}),
                                               source=f"studio_edit:{p.get('type', '')}")
    elif kind == "codemode_recovery":
        pat = recovery_pattern(p.get("calls") or [], p.get("failures") or [])
        if pat:
            outcome["candidate"], outcome["candidate_outcome"] = _candidate(pat, owner)
    with store.LOCK, store.conn() as c:
        c.execute("update improvement_events set processed_at = ?, outcome_json = ? where event_id = ?",
                  (store.now(), store.dumps(outcome), job.get("event_id", "")))
    return outcome


# ---------------------------------------------------------------- review of candidates


def candidates(status: str = "pending_review") -> list[dict[str, Any]]:
    return store.rows("select candidate_id, kind, title, status, evidence_count, body_md, created_at, updated_at from improvement_candidates "
                      "where status = ? order by evidence_count desc, updated_at desc", (status,))


def _reviewer(principal: Any) -> str:
    audit = getattr(principal, "audit_id", "") or ""
    if not audit:
        raise PermissionError("Sign in to review candidate skills.")
    return audit


def reject(principal: Any, candidate_id: str, note: str = "") -> dict[str, Any]:
    who = _reviewer(principal)
    with store.LOCK, store.conn() as c:
        n = c.execute("update improvement_candidates set status = 'rejected', reviewed_by = ?, reviewed_at = ?, review_note = ? "
                      "where candidate_id = ? and status = 'pending_review'", (who, store.now(), note[:300], candidate_id)).rowcount
    if not n:
        raise ValueError("That candidate isn't waiting for review.")
    return {"candidate_id": candidate_id, "status": "rejected"}


def promote(principal: Any, candidate_id: str, *, confirm: bool = False, skills_dir: Path | None = None) -> dict[str, Any]:
    """Explicit approval: writes the candidate as a team skill (.claude/skills/<slug>/SKILL.md). Never automatic."""
    from backend.core.store import append_audit

    who = _reviewer(principal)
    if confirm is not True:
        raise PermissionError("Promoting a candidate needs an explicit confirmation.")
    r = store.rows("select * from improvement_candidates where candidate_id = ?", (candidate_id,))
    if not r or r[0]["status"] != "pending_review":
        raise ValueError("That candidate isn't waiting for review.")
    body = r[0]["body_md"].replace("status: pending_review", "status: approved")
    body = body.replace("Not active until a reviewer approves it.", "Approved for the team after review.")
    slug = re.search(r"(?m)^name: (.+)$", body).group(1).strip()
    root = skills_dir or (Path(__file__).resolve().parents[3] / ".claude" / "skills")
    target = root / slug / "SKILL.md"
    if target.exists():
        raise ValueError("A skill with that name already exists.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, "utf-8")
    with store.LOCK, store.conn() as c:
        c.execute("update improvement_candidates set status = 'approved', reviewed_by = ?, reviewed_at = ? where candidate_id = ?",
                  (who, store.now(), candidate_id))
    append_audit(who, "aios", "promote_skill", candidate_id, "ALLOW", f"candidate promoted to {slug}")
    return {"candidate_id": candidate_id, "status": "approved", "skill": str(target)}


# ---------------------------------------------------------------- Studio edits


def _on_studio_edit(principal: Any, art: dict[str, Any], before: dict[str, Any], after: dict[str, Any], author: str) -> None:
    if author == "human":
        capture("studio_edit", principal, {"type": art.get("type", ""), "artifact_id": art.get("artifact_id", ""),
                                           "version": art.get("version"), "before": before, "after": after})


def _register() -> None:
    from backend.aios import studio

    studio.on_edit(_on_studio_edit)


_register()
