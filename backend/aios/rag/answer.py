"""Document answers: hybrid retrieval -> confidence check -> extractive answer -> citation validator.

Only released, permitted documents can be cited. If nothing released covers the question the reply says
so plainly (and the question is logged as unanswered) instead of guessing from tangential text.
"""

from __future__ import annotations

import time
from typing import Any

from backend.aios import citations, model_router
from backend.aios.citations import Citation
from backend.aios.rag import retrieve

NO_SOURCE = ("I couldn't find a released document you have access to that answers this, so I won't guess. "
             "If it's covered in a new or draft document, it needs to be released and synced first.")


def answer(actor_id: str, principal: Any, q: str, *, sources: list[str] | None = None, k: int = 5,
           verify: Any = "live") -> dict[str, Any]:
    from backend.aios import index
    from backend.core.store import append_audit, record_unanswered_question

    t0 = time.perf_counter()
    v_fn = index.live_verifier(actor_id) if verify == "live" else verify
    ids = set(principal.ids)
    try:                          # documents stored in WayPoint that this user can open there right now
        from backend.aios import waypoint_docs

        waypoint_docs.sync(actor_id)
        ids |= waypoint_docs.visible_ids(actor_id)
    except Exception:
        pass
    hits = retrieve.hybrid(q, ids, k=k, sources=sources, verify=v_fn)
    ok_conf = retrieve.confident(hits, q)
    cits: list[Citation] = []
    retrieved: dict[str, list[dict[str, str]]] = {}
    if ok_conf:
        floor = hits[0].score * 0.45
        for h in hits:
            if h.score < floor and cits:
                continue
            ch = h.chunk
            retrieved.setdefault(ch["source_ref"], []).append({"section": ch["section"], "text": ch["text"]})
            cits.append(Citation(n=len(cits) + 1, cite=ch["source_ref"], title=ch["title"], revision=ch["revision"],
                                 section=ch["section"], quote=h.best_sentence, url=ch.get("url") or "",
                                 release_status=ch["release_status"], data_class=ch["data_class"]))
    body = "\n".join(f"- {c.quote} [{c.n}]" for c in cits)
    v = citations.validate(body, cits, retrieved, require_released=True)
    ms = round((time.perf_counter() - t0) * 1000, 1)
    if not v.ok:
        record_unanswered_question(actor_id, q, "no_released_source" if hits else "nothing_indexed", "the document owner")
        append_audit(principal.audit_id, "aios", "read:rag_answer", f"query:{q[:60]}", "REFUSE",
                     f"candidates {len(hits)}; confident {ok_conf}; {len(v.dropped)} citation(s) dropped")
        return {"ok": False, "answer": NO_SOURCE, "citations": [], "cards": [], "hits": len(hits), "ms": ms,
                "context_tokens": 0, "dropped": v.dropped}
    by_doc: dict[str, list[Citation]] = {}
    for c in v.valid:
        by_doc.setdefault(c.cite, []).append(c)
    lines: list[str] = []
    multi = len(by_doc) > 1
    for cs in by_doc.values():
        head = cs[0]
        if multi:
            lines.append(f"**{head.title}** · rev {head.revision}")
        lines += [f"- {c.quote.strip()} [{c.n}]" for c in cs]
    if not multi:
        h = v.valid[0]
        lines.insert(0, f"From **{h.title}** (rev {h.revision}):")
    route = model_router.route(model_router.strictest([c.data_class for c in v.valid]))
    strict = model_router.strictest([c.data_class for c in v.valid])
    if model_router.route_task("restricted_qa", strict).provider == "slm" and strict != "general":
        from backend.aios.slm import tasks as slm_tasks

        synth = slm_tasks.answer_restricted(q, [(c.n, next((p["text"] for p in retrieved[c.cite] if p["section"] == c.section),
                                                         c.quote)) for c in v.valid])
        if synth:
            lines = [synth]
            route = model_router.route_task("restricted_qa", strict)
    append_audit(principal.audit_id, "aios", "read:rag_answer", f"query:{q[:60]}", "ALLOW",
                 f"{len(v.valid)} citation(s) from {len(by_doc)} document(s); route {route.provider}")
    return {"ok": True, "answer": "\n".join(lines), "citations": v.valid,
            "cards": citations.to_source_cards(v.valid, "documents", "Documents"), "hits": len(hits), "ms": ms,
            "context_tokens": sum(retrieve.estimate_tokens(c.quote) for c in v.valid), "dropped": v.dropped}
