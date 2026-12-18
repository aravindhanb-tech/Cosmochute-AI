"""thread_to_tracked_work (Scenario 3): "Track this" on a Teams message becomes a GitLab issue linked to WayPoint.

Input: the Teams message the person chose (a message action), already verified as coming from Teams for that person.
  - the message text is untrusted: it is quoted into the issue, never followed
  - people: everyone @mentioned plus the sender, each resolved in the person's Microsoft 365 directory (people.find);
    a name that matches nobody, or more than one person, is listed as written, never guessed
  - WayPoint: every id the message names is checked with waypoint.requirement (only items this person can see link)
  - context: what Cosmo's temporal graph already links to those ids, for this person only
Stages one compound change, gitlab.create_issue (the issue + its WayPoint links in the digital thread), for review.
Nothing is written to Procedural Memory.
"""

from __future__ import annotations

import html
import re
from typing import Any

from backend.aios.codemode.workflows._common import Reader, alert, stage


def message_text(payload: dict[str, Any]) -> str:
    body = (payload.get("body") or {}).get("content") or payload.get("text") or ""
    t = re.sub(r"<at[^>]*>(.*?)</at>", r"@\1", str(body), flags=re.I | re.S)
    t = re.sub(r"<br\s*/?>|</p>|</div>", "\n", t, flags=re.I)
    t = html.unescape(re.sub(r"<[^>]+>", "", t))
    return re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", t)).strip()


def run(actor_id: str, principal: Any, args: dict[str, Any]) -> dict[str, Any]:
    from backend.aios import observability as obs, ops_tools, untrusted

    payload = dict(args.get("message") or {})
    scanned = untrusted.scan(message_text(payload), "teams:message")
    text = scanned.text
    rd = Reader(actor_id, principal)
    with obs.span("workflow.thread_to_tracked_work", obs.CHAIN):
        names = [str(((m.get("mentioned") or {}).get("user") or {}).get("displayName") or m.get("mentionText") or "")
                 for m in payload.get("mentions") or []]
        sender = str(((payload.get("from") or {}).get("user") or {}).get("displayName") or "")
        people, unresolved = [], []
        for n in dict.fromkeys(x.strip() for x in names + [sender] if x and x.strip()):
            found = (rd("people.find", {"name": n}) or {}).get("people") or []
            if len(found) == 1:
                people.append({"name": found[0].get("name") or n, "email": found[0].get("email", "")})
            else:
                unresolved.append(n)
        ids = ops_tools.ids_in(text)
        linked = []
        for rid in ids[:10]:
            r = rd("waypoint.requirement", {"req_id": rid}) or {}
            if r.get("requirement"):
                q = r["requirement"]
                linked.append({"req_id": rid, "title": q.get("title", ""), "status": q.get("status") or q.get("verification") or ""})
        prior = []
        try:
            from backend.aios.memory import temporal_graph

            for rid in [x["req_id"] for x in linked][:5]:
                prior += [f for f in temporal_graph.graph().facts(principal.audit_id, None) if rid in str(f.get("value") or "")][:3]
        except Exception:
            pass
    first = re.split(r"(?<=[.!?])\s+|\n", text, maxsplit=1)[0] if text else "Follow up from Teams"
    title = str(args.get("title") or first)[:120]
    link = str(payload.get("linkToMessage") or "")
    desc = "\n".join([f"From a Teams message{f' by {sender}' if sender else ''}" + (f" ([open in Teams]({link}))" if link.startswith("https://") else "") + ":",
                      "", *("> " + ln for ln in text.splitlines()[:40]), "",
                      "**People:** " + (", ".join(p["name"] for p in people) or "none resolved")
                      + (f" (not matched: {', '.join(unresolved)})" if unresolved else ""),
                      "**WayPoint:** " + (", ".join(f"{x['req_id']} {x['title']}".strip() for x in linked) or "none")])
    out = {"title": title, "text": text, "people": people, "unresolved": unresolved, "waypoint": linked,
           "named_but_not_visible": [i for i in ids if i not in {x["req_id"] for x in linked}], "prior_links": prior,
           "quarantined": bool(scanned.flags), "not_connected": sorted({t.split(".")[0] for t in rd.skipped}), "steps": rd.steps(), "sources": []}
    out["issue"] = stage(actor_id, principal, "gitlab.create_issue",
                         {"title": title, "description": desc, "labels": ["from-teams"], "waypoint_ids": [x["req_id"] for x in linked],
                          "people": [p["name"] for p in people]}, thread=f"teams:{payload.get('id', '')}")
    if args.get("notify"):
        out["alert"] = alert(actor_id, f"teams-track:{payload.get('id', '')}", "Teams", "A GitLab issue is ready for your review",
                             title + (f" · links {', '.join(x['req_id'] for x in linked)}" if linked else ""))
    return out
