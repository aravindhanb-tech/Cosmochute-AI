"""spec_change_impact_check (Scenario 2): a SharePoint / OneDrive spec changed. Which open merge requests does it affect?

Reads (credential proxy, the person's own sign-in):
  sharepoint.spec_changes {cite}   the document read fresh (Docling, local) and compared with the last version seen:
                                   changed / added / removed requirement statements with page or section
  gitlab.list_mrs                  open merge requests and the requirement ids they name
  gitlab.mr_inspect {number}       for each affected merge request, the files it changes
Stages, per affected merge request: gitlab.mr_discussion (a comment quoting the changed requirement, before -> after,
with the document name and page), for the person's Inspect Diff -> Approve & Commit.
Sources: the changed document only (name + page / section), because it was really read.
"""

from __future__ import annotations

from typing import Any

from backend.aios.codemode.workflows._common import Reader, alert, stage

MAX_MRS = 5


def _comment(doc: dict[str, Any], hits: list[dict[str, Any]]) -> str:
    lines = [f"**Specification changed:** [{doc.get('name')}]({doc.get('web_url')})" if doc.get("web_url") else
             f"**Specification changed:** {doc.get('name')}", "",
             "This merge request names requirements whose text changed. Please check the implementation still matches:", ""]
    for h in hits[:8]:
        where = f" ({h['where']})" if h.get("where") else ""
        if h.get("before"):
            lines += [f"- **{', '.join(h['ids'])}**{where}", f"  - before: “{h['before'][:280]}”", f"  - now: “{h['text'][:280]}”"]
        else:
            lines += [f"- **{', '.join(h['ids'])}**{where} {'added' if h.get('kind') == 'added' else 'removed'}: “{h['text'][:280]}”"]
    lines += ["", "_Prepared by Cosmo from the document text; reviewed and approved before posting._"]
    return "\n".join(lines)


def run(actor_id: str, principal: Any, args: dict[str, Any]) -> dict[str, Any]:
    from backend.aios import observability as obs

    rd = Reader(actor_id, principal)
    with obs.span("workflow.spec_change_impact_check", obs.CHAIN):
        ch = rd("sharepoint.spec_changes", {"cite": str(args.get("cite") or "")})
        if not ch:
            return {"status": "not_read", "not_connected": sorted({t.split(".")[0] for t in rd.skipped}), "sources": [], "steps": rd.steps()}
        doc = ch.get("document") or {}
        touched = [{**s, "kind": k} for k in ("changed", "added", "removed") for s in ch.get(k) or []]
        ids = {i for s in touched for i in s.get("ids") or []}
        affected = []
        if ids and not ch.get("baseline"):
            mrs = rd("gitlab.list_mrs", {}) or {}
            for m in mrs.get("items") or []:
                hit_ids = sorted(ids & {x.upper() for x in m.get("linked_ids") or []})
                if not hit_ids:
                    continue
                insp = rd("gitlab.mr_inspect", {"number": m["number"]}) or {}
                affected.append({"number": m["number"], "title": m.get("title", ""), "url": m.get("html_url") or "",
                                 "ids": hit_ids, "files": [f.get("filename") for f in insp.get("files") or []][:20],
                                 "hits": [s for s in touched if set(s.get("ids") or []) & set(hit_ids)]})
                if len(affected) >= MAX_MRS:
                    break
    where = sorted({s["where"] for s in touched if s.get("where")})
    sources = [{"title": doc.get("name", ""), "url": doc.get("web_url", ""), "cite": doc.get("cite", ""),
                "section": ", ".join(where[:3])}] if doc.get("name") else []
    out = {"status": "baseline" if ch.get("baseline") else "compared", "document": doc, "changes": touched, "affected": affected,
           "sources": sources, "not_connected": sorted({t.split(".")[0] for t in rd.skipped}), "steps": rd.steps()}
    if args.get("stage_comments"):
        out["comments"] = [{"mr": a["number"], **stage(actor_id, principal, "gitlab.mr_discussion",
                                                      {"number": a["number"], "mr_title": a["title"], "body": _comment(doc, a["hits"]),
                                                       "reason": f"{doc.get('name')} changed {', '.join(a['ids'])}"},
                                                      thread=f"spec:{doc.get('cite')}")} for a in affected]
    if args.get("notify") and touched and not ch.get("baseline"):
        out["alert"] = alert(actor_id, f"spec:{doc.get('cite')}:{ch.get('fingerprint', '')}", "SharePoint", f"{doc.get('name')} changed",
                             f"{len(touched)} requirement statement{'s' if len(touched) != 1 else ''} changed"
                             + (f" · affects {', '.join('!' + str(a['number']) for a in affected)}" if affected else " · no open merge request names them"),
                             urgent=bool(affected))
    return out
