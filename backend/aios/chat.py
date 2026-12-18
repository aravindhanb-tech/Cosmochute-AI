"""Deterministic chat router for Mission Control. Runs before the general planner.

The intent and every argument are parsed from the person's own message with regexes (provenance
`user_intent`). Nothing read from a tool is ever parsed for intents. Returns the AskResponse shape the
frontend already renders, plus `os_action` for the gate card (tier badge, draft result, approval).
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

from backend.aios import gate, identity, index, untrusted
from backend.aios.citations import Citation
from backend.aios.gate import GateDenied
from backend.aios.identity import IdentityDenied

U = untrusted.USER_INTENT
_N = r"#?\s*(\d{1,7})"

MS_READ_ONLY = ("Microsoft Teams and SharePoint are read-only for Cosmo: I can read your chats, channels, meetings and files, "
                "but I don't post or change anything there. The one exception is booking a meeting on your calendar, "
                "which you review and approve first.")

INTENTS: list[tuple[str, re.Pattern[str]]] = [
    ("merge_mr", re.compile(r"\bmerge\s+(?:the\s+)?(?:gitlab\s+)?(?:mr|merge\s*request)\s*!?\s*(\d{1,7})", re.I)),
    ("merge_pr", re.compile(rf"\bmerge\s+(?:the\s+)?(?:pr|pull\s*request)\s*{_N}", re.I)),
    ("approve_cr", re.compile(r"\bapprove\s+(?:the\s+)?(?:change\s*request\s+|cr\s+)?((?:CR|CRN)-[\w-]+)", re.I)),
    ("book_meeting", re.compile(r"\b(?:book|schedule|set\s*up|arrange|create|organi[sz]e|send\s+(?:an?\s+)?invite)\b.{0,30}\b"
                                r"(?:meeting|call|sync|catch[\s-]?up|1:1|one[\s-]on[\s-]one|session|invite|invitation|teams\s+call)\b", re.I)),
    ("post_teams", re.compile(r"\bpost\b.*\b(?:to|in)\b.*\bteams\b.*\bchannel\b", re.I)),
    ("draft_fix_mr", re.compile(r"\b(?:draft|raise|open|create|stage)\b.{0,30}\b(?:fix\s+)?(?:draft\s+)?(?:mr|merge\s*request)\b", re.I)),
    ("draft_fix_pr", re.compile(r"\b(?:draft|raise|open|create|stage)\b.{0,30}\b(?:fix\s+)?(?:draft\s+)?(?:pr|pull\s*request)\b", re.I)),
    ("draft_cr", re.compile(r"\b(?:draft|prepare|propose)\b.{0,30}\b(?:cr|change\s*request)\b", re.I)),
    ("prepare_card", re.compile(r"\b(?:prepare|draft)\b.{0,30}\b(?:teams\s+)?(?:summary\s+)?card\b", re.I)),
    ("diagnose", re.compile(rf"\b(?:diagnose|debug|investigate|fix|why\s+(?:is|does|did))\b.{{0,40}}\b(issue|bug|pr|pull\s*request|run)\s*{_N}", re.I)),
    ("pr_inspect", re.compile(rf"\b(?:diff|inspect|review|show|check|open|look\s+at)\b.{{0,25}}\b(?:pr|pull\s*request)\s*{_N}|\b(?:pr|pull\s*request)\s*{_N}\b.{{0,25}}\b(?:diff|changes)\b", re.I)),
    ("teams", re.compile(r"\b(?:who\s+(?:has\s+)?(?:messaged|pinged|texted|mentioned|tagged|dm'?d)|mention(?:ed|s)?\s+me|@mentions?|teams\s+(?:messages|activity|mentions)|my\s+(?:messages|mentions|chats))\b", re.I)),
    ("calendar", re.compile(r"\b(?:who\s+(?:has\s+)?(?:booked|scheduled|invited|set\s+up)|booked\s+(?:a\s+)?(?:meeting|time|call)|meetings?\s+(?:with\s+me|booked|on\s+my)|my\s+(?:calendar|meetings|bookings))\b", re.I)),
    ("brief", re.compile(r"\b(?:brief|summari[sz]e|summary|tl;?dr|overview)\b", re.I)),
    ("list_prs", re.compile(r"\b(?:open|list|show|my|any|pending)\b.{0,15}\b(?:prs|pull\s*requests)\b|^\s*(?:prs|pull\s*requests)\s*\??$", re.I)),
    ("list_issues", re.compile(r"\b(?:open|list|show|any)\b.{0,15}\b(?:github\s+)?issues\b", re.I)),
    ("sync", re.compile(r"\b(?:sync|index|re-?index)\b.{0,20}\b(?:sharepoint|waypoint|documents|docs|specs)\b", re.I)),
    ("requirement", re.compile(r"\b(?:impact|thread|linked|trace|depends|affect)\w*\b", re.I)),
]

_DOC_HINT = re.compile(r"\b(?:doc|document|spec|specification|file|pdf|docx|icd|report|plan|sharepoint)\b", re.I)
_FENCE = re.compile(r"```(?:file|path)?[:=]\s*([^\n`]+)\n(.*?)```", re.S)


def _resp(answer: str, tool_label: str, t0: float, *, cards: list[dict[str, Any]] | None = None, special: str | None = None,
          os_action: dict[str, Any] | None = None, mode: str = "aios_agent", data_mode: str = "Live from your connected apps") -> dict[str, Any]:
    cards = cards or []
    return {"type": "text", "special_state": special, "answer": answer, "sources": [c["cite"] for c in cards],
            "source_cards": cards, "os_action": os_action, "mode": mode, "data_mode": data_mode,
            "recall_ms": round((time.perf_counter() - t0) * 1000, 1), "tier_hit": "aios", "zero_llm_replay": True,
            "tokens_used": 0, "tool_calls": 1, "chained_plan": [],
            "tool_steps": [{"id": "aios_step", "tool": tool_label, "label": (os_action or {}).get("summary", f"Checked {tool_label}"),
                            "detail": {"approval_required": "waiting for your approval", "drafted": "draft ready",
                                       "blocked": "not possible right now"}.get((os_action or {}).get("status", ""), "done"),
                            "status": "ok", "duration_ms": round((time.perf_counter() - t0) * 1000, 1), "source_ref": None}]}


def _cards(cits: list[Citation], tool_id: str, tool_name: str) -> list[dict[str, Any]]:
    seen, out = set(), []
    for c in cits:
        key = (c.cite, c.section)
        if key in seen:
            continue
        seen.add(key)
        out.append({"cite": c.cite, "title": c.title, "label": f"[{c.n}] {c.label()}", "kind": tool_name, "tool_id": tool_id, "tool_name": tool_name,
                    "url": c.url, "revision": c.revision, "section": c.section})
    # The UI keys chips by cite; keep one chip per document, label lists the cited sections.
    merged: dict[str, dict[str, Any]] = {}
    for card in out:
        m = merged.setdefault(card["cite"], {**card, "sections": []})
        m["sections"].append(card["section"])
    for m in merged.values():
        from backend.aios.doc_summary import clean_heading

        heads = [clean_heading(y) for x in m["sections"] if x for y in re.split(r",\s+(?=s\d+\s)", x)]
        short = [h if len(h) <= 40 else h[:39].rsplit(" ", 1)[0] + "…" for h in dict.fromkeys(h for h in heads if h)]
        secs = ", ".join(short[:3]) + (f" +{len(short) - 3}" if len(short) > 3 else "")
        m["label"] = f"{m['label'].split(' · § ')[0]}" + (f" · § {secs}" if secs else "")
    return list(merged.values())


def _skipped(lines: list[str], skipped: list[str]) -> None:
    if skipped:
        lines.append("")
        lines += [f"_{s}_" for s in skipped]


# ---------------------------------------------------------------- formatters

def _fmt_teams(r: dict[str, Any]) -> str:
    lines = [f"**Teams activity since {r['since'][:10]}**", ""]
    if r["messaged_me"]:
        lines.append(f"**Messaged you ({len(r['messaged_me'])})**")
        for m in r["messaged_me"][:12]:
            where = m["topic"] or {"oneOnOne": "1:1 chat", "group": "group chat", "meeting": "meeting chat"}.get(m["chat_type"], "chat")
            lines.append(f"- **{m['from']}** · {where} · {(m['when'] or '')[:16].replace('T', ' ')} — “{m['preview'][:160]}”"
                         + (f" · [Open in Teams]({m['web_url']})" if m["web_url"] else ""))
    else:
        lines.append("Nobody new messaged you in your chats in this window.")
    lines.append("")
    if r["mentions"]:
        lines.append(f"**@Mentioned you ({len(r['mentions'])})**")
        for m in r["mentions"][:12]:
            lines.append(f"- **{m['from']}** in {m['where']} · {(m['when'] or '')[:16].replace('T', ' ')} — “{m['text'][:160]}”"
                         + (f" · [Open in Teams]({m['web_url']})" if m["web_url"] else ""))
    else:
        lines.append("No @mentions of you found in your chats or channels in this window.")
    if r.get("quarantine_note"):
        lines += ["", "_Some text looked like instructions to an AI, so I showed it as plain text only._"]
    _skipped(lines, r["skipped"])
    return "\n".join(lines)


def _fmt_calendar(r: dict[str, Any]) -> str:
    b = r["bookings"]
    lines = [f"**Meetings others booked with you (next {r['window_days']} days): {len(b)}**", ""]
    for e in b[:20]:
        resp = {"accepted": "✅ accepted", "tentativelyAccepted": "❔ tentative", "declined": "❌ declined"}.get(e["response"] or "", "⏳ not answered")
        lines.append(f"- **{(e['start'] or '')[:16].replace('T', ' ')} UTC** · {e['subject']} — booked by **{e['organizer']}**"
                     + (f" on {e['booked_at'][:10]}" if e.get("booked_at") else "") + f" · {resp}"
                     + (f" · [Open in Outlook]({e['web_url']})" if e.get("web_url") else ""))
    if not b and not r["skipped"]:
        lines.append("No meetings organised by someone else in this window.")
    if r.get("awaiting_reply"):
        lines += ["", f"{len(r['awaiting_reply'])} invitation(s) still need your reply."]
    _skipped(lines, r["skipped"])
    return "\n".join(lines)


def _fmt_brief(r: dict[str, Any]) -> tuple[str, list[dict[str, Any]], str | None]:
    d = r["document"]
    status = {"released": "Released", "draft": "Draft (not released)"}.get(d["release_status"], "Not marked as released")
    lines = [f"**[{d['name']}]({d['web_url']})** · revision {d['revision']} · {status}", ""]
    if not r["points"]:
        return ("I opened the document but couldn't pull a reliable summary from it, so I won't guess.", [], "dont_know")
    lines += [f"- {p['text']} [{p['n']}]" for p in r["points"]]
    ids = r["referenced_ids"]["requirements"] + r["referenced_ids"]["change_requests"]
    if ids:
        lines += ["", "Mentions " + ", ".join(ids[:12])]
    if r.get("quarantine_note"):
        lines += ["", "_Some text looked like instructions to an AI, so I treated it as plain text only._"]
    if r.get("alternatives"):
        lines += ["", "_Other matches: " + "; ".join(a["name"] for a in r["alternatives"]) + "_"]
    return "\n".join(lines), _cards(r["citations"], "m365", "SharePoint"), None


def _fmt_xc(xc: dict[str, Any]) -> list[str]:
    lines = ["", "**Requirement & spec cross-check**"]
    if not xc["ids"]["requirements"] and not xc["ids"]["change_requests"]:
        return lines + ["- No WayPoint requirement or CR id referenced."]
    for r in xc["requirements"]:
        lines.append(f"- **{r['req_id']}** " + (f"({r['status'] or 'in WayPoint'}): {r['title']} — “{r['shall'][:200]}”" if r["found"] else "— ⚠ not found in WayPoint"))
    for s in xc["specs"]:
        lines.append(f"  - Spec [{s.n}] {s.label()}: “{s.quote[:160]}”")
    for t in xc["thread"][:8]:
        lines.append(f"  - Thread via {t['via']}: {t['type']} {t['ref']} {t['title'][:80]} ({t['status'] or 'linked'})")
    if xc["denied"]:
        lines.append(f"- Hidden: {len(xc['denied'])} requirement(s) in WayPoint projects you aren't a verified member of")
    return lines


def _gate_action(out: dict[str, Any], summary: str) -> dict[str, Any] | None:
    """Card data for an action the user asked for. Plain lookups (READ) get no card: the answer is enough."""
    if out["tier"] == "READ":
        return None
    return {"tool": out["tool"], "tier": out["tier"], "principal": out["principal"], "status": out["status"], "summary": summary,
            "approval": out.get("approval"), "draft": (out.get("result") or {}) if out["tier"] == "DRAFT" else None}


# ---------------------------------------------------------------- router

def _doc_args(q: str) -> dict[str, Any] | None:
    m = re.search(r"m365:[\w!.,:@=\-]+", q)
    if m:
        return {"cite": m.group(0)}
    m = re.search(r"https://[^\s>)]+", q)
    if m and ("sharepoint" in m.group(0) or "onedrive" in m.group(0) or "1drv" in m.group(0)):
        return {"url": m.group(0)}
    m = re.search(r"[\"“']([^\"”']{3,120})[\"”']", q)
    if m:
        return {"query": m.group(1)}
    if not _DOC_HINT.search(q):
        return None
    m = re.search(r"\b(?:of|on|for|about)\s+(?:the\s+)?(.+?)(?:\s+(?:document|doc|spec|file))?\s*[?.!]*$", q, re.I)
    target = (m.group(1) if m else re.sub(r"\b(brief|summari[sz]e|summary|tl;?dr|overview|me|a|the|give|please|doc(ument)?|spec|file)\b", "", q, flags=re.I)).strip()
    return {"query": target} if len(target) >= 3 else None


def try_handle(actor_id: str, question: str, extra: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Return a response for an OS intent, or None to let the general planner answer."""
    t0 = time.perf_counter()
    extra = extra or {}
    q = (question or "").strip()
    intent, m = next(((n, rx.search(q)) for n, rx in INTENTS if rx.search(q)), (None, None))
    if intent == "requirement" and not re.search(r"\b(?:REQ-\d{3,}|[A-Z]{2,6}-[A-Z]{2,6}-\d{3,}|(?:CR|CRN)-\d{2,})\b", q):
        intent = None
    if intent == "brief" and _doc_args(q) is None:
        intent = None
    if intent in ("brief", "sync") or not intent:
        from backend.aios import doc_files

        if doc_files.filename_in(q):
            return None          # a named file: the planner searches every place it could be, not only SharePoint
    if not intent:
        return None
    try:
        return _dispatch(actor_id, intent, m, q, extra, t0)
    except IdentityDenied as e:
        return _resp(str(e), "Microsoft 365", t0, special="access_restricted", mode="fail_closed")
    except GateDenied as e:
        return _resp(f"I can't do that: {e}", "Cosmo", t0, special="access_restricted", mode="fail_closed")
    except PermissionError as e:
        return _resp(str(e), "Microsoft 365", t0, special="access_restricted", mode="fail_closed")
    except ValueError as e:
        return _resp(str(e), "Cosmo", t0, mode="needs_input")


def _dispatch(actor_id: str, intent: str, m: re.Match | None, q: str, extra: dict[str, Any], t0: float) -> dict[str, Any]:
    inv: Callable[..., dict[str, Any]] = lambda name, args: gate.invoke(actor_id, name, args, provenance=U)

    if intent == "teams":
        days = int((re.search(r"(\d{1,2})\s*days?", q) or [None, 7])[1])
        out = inv("teams.activity", {"days": days})
        if out["status"] == "skipped":
            return _resp(out["skipped"], "Microsoft Teams", t0)
        return _resp(_fmt_teams(out["result"]), "Microsoft Teams", t0, os_action=_gate_action(out, "Read Teams chats and mentions"))

    if intent == "calendar":
        days = int((re.search(r"(\d{1,2})\s*days?", q) or [None, 14])[1])
        out = inv("calendar.bookings", {"days": days})
        if out["status"] == "skipped":
            return _resp(out["skipped"], "Calendar", t0)
        return _resp(_fmt_calendar(out["result"]), "Calendar", t0, os_action=_gate_action(out, "Read calendar bookings"))

    if intent == "brief":
        args = _doc_args(q) or {}
        args["focus"] = q
        out = inv("sharepoint.brief", args)
        if out["status"] == "skipped":
            return _resp(out["skipped"], "SharePoint", t0, special="dont_know")
        text, cards, special = _fmt_brief(out["result"])
        return _resp(text, "SharePoint", t0, cards=cards, special=special, data_mode=out["result"]["route"],
                     os_action=_gate_action(out, f"Brief with {len(cards)} validated citation source(s)"))

    if intent == "list_prs":
        out = inv("github.list_prs", {})
        items = out["result"].get("items", [])
        lines = [f"**Open pull requests: {len(items)}**", ""]
        lines += [f"- [#{p['number']}]({p['html_url']}) {p['title']} · `{p['head_ref']}` → `{p['base_ref']}`"
                  + (" · draft" if p.get("draft") else "") + (f" · linked {', '.join(p['linked_ids'])}" if p.get("linked_ids") else "")
                  for p in items[:25]]
        if not items:
            lines.append(out["result"].get("error") or "No open pull requests.")
        return _resp("\n".join(lines), "GitHub", t0, os_action=_gate_action(out, "Listed PRs"))

    if intent == "list_issues":
        out = inv("github.list_issues", {})
        items = out["result"].get("items", [])
        lines = [f"**Open issues: {len(items)}**", ""]
        lines += [f"- [#{i['number']}]({i['html_url']}) {i['title']}" + (f" · linked {', '.join(i['linked_ids'])}" if i.get("linked_ids") else "")
                  for i in items[:25]]
        if not items:
            lines.append(out["result"].get("error") or "No open issues.")
        return _resp("\n".join(lines), "GitHub", t0, os_action=_gate_action(out, "Listed issues"))

    if intent == "pr_inspect":
        n = int(next(g for g in m.groups() if g))
        out = inv("github.pr_inspect", {"number": n})
        r = out["result"]
        pr = r["pr"]
        cs = pr["checks_summary"]
        lines = [f"**[PR #{pr['number']}]({pr['html_url']}) {pr['title']}**",
                 f"`{pr['head_ref']}` → `{pr['base_ref']}` · head `{pr['head_sha'][:12]}` · {'draft · ' if pr['draft'] else ''}"
                 f"checks {cs['total'] - cs['failing'] - cs['pending']}/{cs['total']} passing"
                 + (f" · **{cs['failing']} failing**" if cs["failing"] else ""), "", "**Files changed**"]
        lines += [f"- `{f['filename']}` ({f['status']}, +{f['additions']}/-{f['deletions']})" for f in r["files"][:30]]
        lines += _fmt_xc(r["cross_check"])
        if r["body_flags"]:
            lines += ["", "🛡 The PR description contains instruction-like text. It was treated as data only."]
        diff = "\n".join(f"--- {f['filename']}\n{f['patch']}" for f in r["files"])[:12000]
        lines += ["", "```diff", diff or "(no textual diff)", "```",
                  "", f"Say **diagnose pr {n}** for failing checks, or **merge pr {n}** to stage a two-step approval."]
        return _resp("\n".join(lines), "GitHub", t0, cards=_cards(r["cross_check"]["specs"], "m365", "SharePoint"),
                     os_action=_gate_action(out, f"Inspected PR #{n} diff"))

    if intent == "diagnose":
        kind = m.group(1).lower()
        n = int(m.group(2))
        args = {"run_id": n} if kind == "run" else {"number": n, "kind": "pr" if kind.startswith("p") else "issue"}
        out = inv("github.diagnose", args)
        r = out["result"]
        lines = [f"**Diagnosis: {r['title']}**", ""]
        if r["failed_steps"]:
            lines.append("**Failed steps:** " + ", ".join(r["failed_steps"][:8]))
        if r["hints"]:
            lines += ["**Likely cause**"] + [f"- {h}" for h in r["hints"]]
        for f in r["files"]:
            lines += ["", f"`{f['path']}`" + (f" around line {f['line']}" if f["line"] else ""), "```", f["snippet"], "```"]
        if not (r["hints"] or r["files"] or r["failed_steps"]):
            lines.append("No failing step, stack trace or file path found in the evidence.")
        lines += _fmt_xc(r["cross_check"])
        fp = r["fix_proposal"]
        if fp.get("available"):
            lines += ["", "**Proposed fix (model output — review it; it can only become a draft PR)**", fp["summary"]]
        else:
            lines += ["", f"Fix: {fp.get('reason')}",
                      f"To stage it, say **draft fix PR for #{n}** and include each changed file as a fenced block: ```file: path/to/file.py ...```"]
        if r.get("quarantine_note"):
            lines += ["", "_Some text looked like instructions to an AI, so I showed it as plain text only._"]
        return _resp("\n".join(lines), "GitHub", t0, cards=_cards(r["cross_check"]["specs"], "m365", "SharePoint"),
                     os_action=_gate_action(out, "Diagnosed from live GitHub evidence"))

    if intent == "draft_fix_pr":
        edits = extra.get("edits") or [{"path": p.strip(), "content": c} for p, c in _FENCE.findall(q)]
        ref = re.search(r"#\s*(\d+)", q)
        title = re.search(r"\btitle[d]?\s*[:=]\s*[\"“]?([^\"”\n]{4,120})", q, re.I)
        out = inv("github.draft_fix_pr", {"edits": edits, "ref_number": int(ref.group(1)) if ref else None,
                                          "title": title.group(1) if title else None, "body": extra.get("body", "")})
        r = out["result"]
        if out["status"] == "blocked":
            return _resp(f"Draft not created: {r['blocked']}", "GitHub", t0, os_action=_gate_action(out, "Draft blocked"))
        lines = [f"**Draft PR [#{r['pr']['number']}]({r['pr']['url']}) opened** from `{r['pr']['branch']}`. Nothing was merged.", r["note"]]
        lines += _fmt_xc(r["cross_check"])
        lines += ["", "```diff", r["diff"][:8000], "```"]
        return _resp("\n".join(lines), "GitHub", t0, cards=_cards(r["cross_check"]["specs"], "m365", "SharePoint"),
                     os_action=_gate_action(out, f"Draft PR #{r['pr']['number']} staged"))

    if intent == "draft_fix_mr":
        edits = extra.get("edits") or [{"path": p.strip(), "content": c} for p, c in _FENCE.findall(q)]
        ref = re.search(r"#\s*(\d+)", q)
        title = re.search(r"\btitle[d]?\s*[:=]\s*[\"“]?([^\"”\n]{4,120})", q, re.I)
        if not edits:
            raise ValueError("Tell me the file changes for the fix (a fenced block per file: ```path/to/file ...```), and I'll open a "
                             "draft merge request on a cosmo-fix/* branch.")
        out = inv("gitlab.draft_fix_mr", {"edits": edits, "ref_number": int(ref.group(1)) if ref else None,
                                          "title": title.group(1) if title else None, "body": extra.get("body", "")})
        r = out["result"]
        if out["status"] == "blocked":
            return _resp(f"Draft not created: {r['blocked']}", "GitLab", t0, os_action=_gate_action(out, "Draft blocked"))
        lines = [f"**Draft MR [!{r['mr']['number']}]({r['mr']['url']}) opened** from `{r['mr']['branch']}`. Nothing was merged.", r["note"]]
        lines += _fmt_xc(r["cross_check"])
        return _resp("\n".join(lines), "GitLab", t0, os_action=_gate_action(out, f"Draft MR !{r['mr']['number']} staged"))

    if intent == "merge_mr":
        n = int(m.group(1))
        method = "merge" if re.search(r"\b(no squash|merge commit)\b", q, re.I) else "squash"
        out = inv("gitlab.merge_mr", {"number": n, "method": method})
        return _write_resp(out, "GitLab", t0)

    if intent == "draft_cr":
        rid = re.search(r"\b(REQ-\d{3,}|[A-Z]{2,6}-[A-Z]{2,6}-\d{3,})\b", q)
        reason = re.sub(r"^.*?\b(?:because|to|so that)\b", "", q, flags=re.I).strip() if re.search(r"\b(because|to|so that)\b", q, re.I) else ""
        out = inv("waypoint.draft_cr", {"req_id": rid.group(1) if rid else "", "reason": reason, "title": q[:160]})
        r = out["result"]
        cr = r["change_request"]
        lines = [f"**Drafted {cr['cr_id']}** for **{cr['req_id']}** (kept in Cosmo, not sent to WayPoint).", r["note"]]
        for t, objs in r["impact"].items():
            lines.append(f"- Impacted {t}: " + ", ".join(o["external_ref"] for o in objs[:8]))
        return _resp("\n".join(lines), "WayPoint", t0, os_action=_gate_action(out, f"Drafted {cr['cr_id']}"))

    if intent in ("prepare_card", "post_teams"):
        return _resp(MS_READ_ONLY, "Microsoft Teams", t0, mode="read_only")

    if intent == "merge_pr":
        n = int(m.group(1))
        method = (re.search(r"\b(squash|rebase|merge commit)\b", q, re.I) or [None, "squash"])[1].lower().replace("merge commit", "merge")
        out = inv("github.merge_pr", {"number": n, "method": method})
        return _write_resp(out, "GitHub", t0)

    if intent == "approve_cr":
        out = inv("waypoint.approve_cr", {"cr_id": m.group(1).upper()})
        return _write_resp(out, "WayPoint", t0)


    if intent == "sync":
        principal = identity.resolve_principal(actor_id)
        lines = []
        if re.search(r"sharepoint|docs|documents|specs", q, re.I):
            r = index.sync_sharepoint(actor_id, principal, (_doc_args(q) or {}).get("query", "*"))
            lines.append(r.get("skipped") or f"SharePoint: indexed {len(r['indexed'])} released document(s), skipped {len(r['skipped_files'])} (drafts/unreleased/unreadable).")
        if re.search(r"waypoint", q, re.I):
            r = index.sync_waypoint(actor_id, principal)
            lines.append(r.get("skipped") or f"WayPoint: indexed {len(r['indexed'])} requirement(s).")
        return _resp("\n".join(lines), "Documents", t0)

    if intent == "requirement":
        rid = re.search(r"\b(REQ-\d{3,}|[A-Z]{2,6}-[A-Z]{2,6}-\d{3,}|(?:CR|CRN)-\d{2,})\b", q).group(1).upper()
        if rid.startswith(("CR-", "CRN-")):
            out = inv("ontology.impact", {"obj_id": f"cr:{rid}"})
            impact = out["result"]["impact"]
            lines = [f"**Digital thread for {rid}**"]
        else:
            out = inv("waypoint.requirement", {"req_id": rid})
            r = out["result"]
            impact = r["impact"]
            req = r["requirement"] or {}
            lines = [f"**{rid}** " + (f"{req.get('title', '')} — “{str(req.get('shall_statement') or '')[:300]}”" if req else "— not found in WayPoint")]
            for s in r["specs"]:
                lines.append(f"- Spec: {s['title']} rev {s['revision']} § {s['section']}")
        for t, objs in impact.items():
            lines.append(f"- {t}: " + ", ".join(f"{o['external_ref']} ({o['status'] or 'linked'})" for o in objs[:10]))
        if len(lines) == 1:
            lines.append("No linked objects yet. Sync SharePoint/WayPoint or open the related PRs to build the thread.")
        return _resp("\n".join(lines), "Digital thread", t0, os_action=_gate_action(out, f"Traced {rid}"))

    return _resp("Not supported yet.", "Cosmo", t0)


def _write_resp(out: dict[str, Any], tool_label: str, t0: float) -> dict[str, Any]:
    a = out.get("approval") or {}
    if out["status"] == "blocked":
        text = f"**{a.get('title')}** can't run right now: {a.get('blocked')}"
    elif out["status"] == "already_committed":
        text = f"**{a.get('title')}** was already committed (idempotency key `{a.get('idem_key', '')[:16]}`)."
    else:
        text = (f"**{a.get('title')}** changes things for real, so nothing has happened yet.\n\n"
                "Review the changes on the card below, then approve. "
                f"The request expires in {a.get('expires_in', 0) // 60} min.")
    return _resp(text, tool_label, t0, os_action=_gate_action(out, f"Review and approve: {a.get('title')}"))
