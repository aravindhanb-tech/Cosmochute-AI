# Cosmo Company AI OS: architecture map and phased plan

## 1. Audit: what exists today

| Area | Where | State before this phase | Gap |
|---|---|---|---|
| Chat entry | `backend/server.py::_handle_chat` | Intent first: conversation, then live agent, then document pipeline | A real question with one app selected got a "what would you like?" reply instead of a search |
| Small talk | `backend/aios/conversation.py` | Greetings, thanks and "about" questions get zero tools and no Sources | — |
| Live tools | `backend/aios/m365_tools.py`, `agent.py`, `gate.py` | Meetings, mentions, messages, GitHub and WayPoint run through one gated loop. Missing scopes are named. | No topic search over Teams |
| Document index | `backend/aios/index.py` | FTS5 + 256-dim vector, ACL and release filter in SQL before scoring, live re-check | Reader passages are indexed as-is (no 250–500-word chunks, no section path, no overlap). Score is a linear blend (no RRF), there is no reranker, and exact IDs get no special handling. |
| Citations | `backend/aios/citations.py` | Validates section and quote against the passages retrieved; refuses when nothing is valid | — |
| Legacy RAG | `backend/core/planner_harness.py` | 1.8k lines (role-era recall, LLM synthesis) | Kept as the fallback for uploads. The new RAG path answers document questions first. |
| Procedural memory | `backend/core/memorable_engine.py`, `aios/skills.py` | Legacy engine keyed by role "groups"; skills table with owner and expiry | No unified trace adapter, deterministic synthesis, graph, per-turn injection, consent switch or savings ledger on the AIOS path |
| Ontology | `backend/aios/ontology.py` | Typed objects and links with source ACLs; `impact_summary` | No change detection: an edit in one tool doesn't surface affected items |
| Governance | `gate.py`, `identity.py`, `acl.py`, `untrusted.py`, `model_router.py`, audit chain | READ/DRAFT/WRITE, two-step approval, idempotency, quarantine, data-class routing, hash chain; identity comes from Entra claims and the allowed-account env | — (kept silent in the UI) |
| Feedback | `store.feedback_logs`, `unanswered_questions`, `/api/feedback` | Tables and endpoint exist | Not wired into the AIOS answers or the eval loop |
| Eval | `eval/test_aios.py`, `core/benchmarks.py` | Unit and integration checks | No golden-case harness; no memory off vs read-only comparison |

## 2. Architecture map

```
 Next.js (Amplify) ── /api/chat ──► API (local: server.py · AWS: API Gateway → Lambda api_handler)
                                     │
             ┌───────────────────────┴───────────────────────────┐
             │ 1. Intent router (aios/router.py)                 │
             │    small talk → reply, 0 tools                    │
             │    document question → Hybrid RAG                 │
             │    live lookup / action → agent + live tools      │
             │    repeatable multi-step task → procedural memory │
             └──┬──────────────┬──────────────────┬──────────────┘
                │              │                  │
   ┌────────────▼───┐  ┌───────▼───────────┐  ┌───▼────────────────────────────┐
   │ Hybrid RAG     │  │ Agent loop        │  │ Procedural memory              │
   │ aios/rag/*     │  │ agent.py          │  │ aios/procedural_memory/*       │
   │ chunk → filter │  │ plan → gate.invoke│◄─┤ L4 recall + per-turn injection │
   │ BM25 + dense   │  │ → adapt → compose │  │ Ops: match → replay → record   │
   │ RRF → rerank×2 │  │                   ├─►│ L1 traces (scrubbed)           │
   │ cite-validate  │  │                   │  │ L2 synthesis · L3 graph        │
   └────────┬───────┘  └────────┬──────────┘  └────────────────────────────────┘
            │                   │
            │        ┌──────────▼──────────────────────────────────────┐
            │        │ Governance (silent): gate tiers · approvals ·   │
            │        │ idempotency · quarantine · model router ·       │
            │        │ SHA-256 audit chain · source ACL mirror         │
            │        └──────────┬──────────────────────────────────────┘
            │                   │
   ┌────────▼───────────────────▼───────────────┐   ┌──────────────────────────┐
   │ Connectors: Graph (SharePoint, Teams,      │   │ Ontology / digital thread │
   │ Calendar), GitHub, WayPoint               ├──►│ objects · links · change  │
   └───────────────────────────────────────────┘   │ events → impact feed      │
                                                   └──────────────────────────┘
 Store: SQLite locally  ⇄  Aurora PostgreSQL + pgvector (same tables; infra/aws/schema_aurora_pgvector.sql)
 Background: EventBridge schedule → eventbridge_critic Lambda → ontology.background_check + skill expiry
```

## 3. Phased plan

1. **Router.** Intent-first routing, plus a Teams topic search so a real question says "nothing matched" instead of asking again.
2. **Hybrid RAG.** Section-aware chunker (250–500 words with overlap; tables kept whole). Chunk metadata: title, source system, section path, revision, release status, data class, ACL and a stable `chunk_id`. ACL and release filter before ranking. BM25 and dense lists fused with RRF. Stage-1 reranker uses lexical and ID features; stage-2 uses passage proximity and coverage, with a Bedrock rerank hook. Every answer passes the citation validator or is refused. Sources appear only for documents that were cited.
3. **Procedural memory.**
   - Traces adapter around `gate.invoke`.
   - Deterministic synthesis.
   - Procedure graph with shared prefixes, sub-skills and named gaps.
   - Exact → lexical → semantic recall.
   - Per-turn injection under a time and size cap.
   - Match/Replay/Record with preconditions, postconditions, a WRITE pause and a savings ledger.
   - Consent switch: off, read-only or on.
4. **Ontology.** Change events when a reconciled object's content hash changes, propagated to linked items. An impact feed served to chat and to the background critic.
5. **Feedback.** Thumbs and unanswered-query logging on AIOS answers.
6. **Eval.** Golden-case harness: exact-ID, multi-doc, "I don't know", unauthorised, live tools, and memory off vs read-only. It reports pass rate, tool calls, context tokens and latency.

## 4. What was built

| Layer | Files | Tests |
|---|---|---|
| Intent-first router | `backend/aios/router.py` (used by `server._handle_chat`), `conversation.py`, Teams topic search in `agent.py` / `m365_tools.py` | `eval/test_aios.py` |
| Hybrid RAG | `backend/aios/rag/chunker.py`, `retrieve.py`, `answer.py`; `index.upsert_document` and `index.search` use them | `eval/test_rag.py` |
| Procedural memory | `backend/aios/procedural_memory/` (`traces`, `synth`, `graph`, `recall`, `ops`, `targets`, `scrub`, `store`); hooked into `agent.run` via `Run.recorder` | `eval/test_memory.py` |
| Digital thread | `ontology.change_feed`, `ontology.background_check`, `aios_change_events`; a "Heads-up" line in chat answers; `/api/aios/impact/feed`, `/api/aios/impact/check`; the EventBridge critic with `detail.check = "digital_thread"` | `eval/test_aios.py` |
| Feedback | Thumbs buttons in `AskAndPlanConsole.tsx` → `/api/feedback`. A thumbs-down logs an unanswered question and a failed run on the replayed procedure. | — |
| Consent switch | `/api/aios/memory` and `/api/aios/memory/consent`; "Remembered workflows" control in the Tools space | `eval/test_memory.py` |
| Golden eval | `eval/run_golden.py`, `eval/golden/cases.json` (offline), `eval/golden/live_cases.json` (live); results go to `state/evals/` | — |
| AWS | `infra/aws/schema_aurora_pgvector.sql`: chunk metadata and ACL columns, change events, `pm_*` tables with pgvector | — |

**Run the checks**

```
python eval/test_aios.py
python eval/test_rag.py
python eval/test_memory.py
python eval/run_golden.py
```

For the live golden set, set `COSMO_EVAL_TOKEN` and run `python eval/run_golden.py --live --user <id>`.

**Memory and retrieval settings (environment variables, all optional)**

- `COSMO_MEMORY_MODE`: `on`, `read_only` or `off`. The UI switch overrides it.
- `COSMO_MEMORY_TIMEOUT_MS`: default 250.
- `COSMO_MEMORY_MAX_CHARS`: default 700.
- `COSMO_PROCEDURE_TTL_DAYS`: default 90.
- `COSMO_RERANK_MODEL`: a Bedrock rerank model ARN, used for general-class data only.
- `COSMO_PDF_MAX_PAGES`: default 80.
