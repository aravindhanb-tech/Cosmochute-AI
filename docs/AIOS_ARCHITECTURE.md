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
             │ 1. Intent router (aios/router/__init__.py)                 │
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
| Intent-first router | `backend/aios/router/__init__.py` (used by `server._handle_chat`), `conversation.py`, Teams topic search in `agent.py` / `m365_tools.py` | `eval/test_aios.py` |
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

## 5. Phase 1: LangGraph kernel and semantic model router

| Part | Where | What it does |
|---|---|---|
| Shared state | `backend/aios/kernel/state.py` | `SharedGraphState`: active source, user identity (label only), last tool payload, active entity ids, retrieved documents, studio artifact id, pending action |
| Checkpoints | `backend/aios/kernel/checkpointer.py` | Postgres (`AURORA_PG_DSN` / `COSMO_CHECKPOINT_DSN`) when reachable, else `state/kernel_checkpoints.db` (SQLite) |
| Supervisor | `backend/aios/kernel/supervisor.py` | Per turn: **continue** (short follow-up stays on the active source and re-reads `last_tool_payload`), **switch** (a named app or document takes over at once), **fresh** |
| Sub-graphs | `backend/aios/kernel/subgraphs/` | `m365_teams`, `sharepoint_rag`, `git_engineering`, `waypoint_ops`, `studio_builder` (Phase 4 stub) |
| Human review | `backend/aios/kernel/review.py` | Every staged external change pauses at `interrupt()` (thread `review:<approval id>`); Approve & Commit resumes it only after Inspect Diff, with the idempotency key and reviewed diff hash |
| Policy classifier | `backend/aios/router/policy_classifier.py` | Public / Internal / Confidential / Restricted from document classes, export-control markers and pasted credentials; unknown = Restricted |
| Semantic router | `backend/aios/router/semantic_router.py` | Restricted -> self-hosted model on our network only (never cloud); general -> Bedrock light / standard / heavy by complexity, latency budget and cost cap |

Chat (`router.handle`) runs every signed-in turn through the supervisor; `COSMO_KERNEL=off` answers without it.
Tests: `eval/test_kernel.py`.

## 6. Phase 2: Code Mode over MCP, host-side credential proxy

| Part | Where | What it does |
|---|---|---|
| Typed SDK | `backend/aios/codemode/sdk_generator.py` | Compiles the connected tools (the registry the MCP server lists) into one-line TypeScript stubs per tool, grouped by connector (`ms.teams`, `docs.sharepoint`, `git.github`, `git.gitlab`, `waypoint`, and any new prefix such as `siemens`); only tools the person can use, only the sub-agent's own connectors |
| Sandbox | `backend/aios/codemode/sandbox_runner.py` | Node (one V8 isolate per run) with `--permission` and no `--allow-*` flags: no files, processes, workers or network; empty environment; script compiled in a `vm` context with no `process`/`require`/`fetch` and string code generation off; heap cap, timeout, call and output caps; Linux CPU/file limits |
| Credential proxy | `backend/aios/codemode/mcp_credential_proxy.py` | Runs every call on the host with the person's delegated access (fail closed, missing access named); READ/DRAFT return to the script with credential-looking fields removed; WRITE is staged only, the script is stopped, and the change pauses at the review `interrupt()` |
| Wiring | `kernel/subgraphs/_domain.py`, `kernel/supervisor.py`, `router` | `git_engineering`, `sharepoint_rag`, `waypoint_ops` run turns with 2+ calls as one script; a question naming several sources ("cross") reads them all in one turn. Answers and Sources are rendered from the host's record of what was actually read |

Settings: `COSMO_CODEMODE=on|off`, `COSMO_NODE_PATH` (default: `node` on PATH; Node 25+ required). Tests: `eval/test_codemode.py`.

## 7. Phase 3: Connected Context + dual-engine memory

| Part | Where | What it does |
|---|---|---|
| Store | `backend/aios/memory/store.py` | Aurora PostgreSQL + pgvector (`vector(256)`, cosine) when `COSMO_MEMORY_DSN` / `AURORA_PG_DSN` is reachable, else `state/living_memory.db`; a separate database from procedural memory |
| Connected Context | `memory/connected_context.py` | Pointers (no content) to people, chats, meetings, documents, issues/PRs, WayPoint items, recorded from the person's own reads; visible to the owner or explicitly shared groups, and only while they can still use the tool that read it |
| Living Memory | `memory/living_memory.py` | Preferences, style, relationships, facts per person or team; one current value per slot, older ones `superseded_by` with a `supersedes` edge; repeats raise confidence |
| Consolidator | `memory/consolidator.py` | After each turn, off the request path (in-process queue in dev; SQS / EventBridge + `lambda_handler` in production); learns only from the person's words; never writes procedural memory |
| Quartermaster | `memory/quartermaster.py` | Before the supervisor: a token-budgeted packet (verified procedure for the sub-graph, current facts, visible pointers) for the model prompt and trace; never Sources |

Tests: `eval/test_living_memory.py`.

## 8. Phase 4: turn protocol, Studio, Teams cards, personalization

| Part | Where | What it does |
|---|---|---|
| Turn envelope | `backend/aios/protocol/envelope.py` | One request/response shape: Entra identity, modalities (text, mic transcript, images, files), `target_language`, `studio_artifact` (type, id, versioned patch), `delegated_subtasks`, `pending_approval`. Audio in or out is refused; agents may post only for the signed-in person. Legacy chat bodies still work. |
| Studio | `backend/aios/studio/`, `kernel/subgraphs/studio_builder.py` | Docs, Slides, Dashboards and Web previews built only from live tool results (or what the conversation already read), edited by chat or in the pane as JSON-Patch versions with diffs; export MD / HTML / CSV / JSON; owner-only. |
| Studio pane | `frontend/src/components/StudioPane.tsx` | Side-by-side workspace: preview, version picker, changes, inline edit, export. Nothing added to the sidebar. |
| Teams cards | `backend/aios/protocol/teams_cards.py`, `teams/manifest.template.json`, `scripts/package_teams_app.py` | Adaptive Cards 1.5 (Universal Actions) for approvals (Inspect Diff, then Approve & Commit), Studio summaries and notifications. `refresh.userIds` = the requester only; every invoke re-checks the caller's Entra object id; `/api/teams/invoke` accepts only Bot Framework-signed requests. |
| Personalization | `backend/aios/protocol/personalize.py` | Language from this message, then Living Memory ("reply in German"), then the Entra profile's preferredLanguage; translation on the router's light tier (Restricted text only on our own model); citations must survive or the original is kept. |

Tests: `eval/test_studio_protocol.py`.

### Server-driven UI blocks (one contract for every client)

| Part | Where | What it does |
|---|---|---|
| Contract | `backend/aios/protocol/ui_blocks.py` → `schemas/ui_blocks.schema.json` | Strict Pydantic v2 models: `DailyBriefBlock`, `MeetingDetailBlock`, `TeamsSummaryBlock`, `GitLabMRStatusBlock`, `WayPointMilestoneBlock`, `DoclingExcerptBlock`, `ApprovalDiffBlock` (discriminated on `type`), plus `ToolRunStrip`, `DocumentSource`, `TurnResponse` and the stream events. Regenerate the schema with `python -m backend.aios.protocol.ui_blocks`; clients generate their types from that file. |
| Synthesizer | `backend/aios/response/synthesizer.py` | Builds the blocks, the tool-run strip (server, latency, exact missing Microsoft permission) and Sources from the turn's tool results. No model calls. Sources only when a document was actually read. |
| `POST /api/turn` | `backend/aios/protocol/turn.py` | Same path as `/api/chat` (identity, kernel, policy, approvals); returns `TurnResponse` (`turn_id`, `thread_id`, `trace_id`, `active_source`, `answer_markdown`, `tool_run`, `ui_blocks`, `sources`, `pending_approval`). `/api/chat` responses also carry `ui_blocks`, `tool_run` and `document_sources`. |
| `GET /api/stream` | `backend/aios/protocol/events.py` | Server-Sent Events per signed-in person: `workflow_alert`, `approval_pending`, `approval_committed`, `turn_progress`; `Last-Event-ID` catch-up; heartbeats. `COSMO_STREAM_ALERT_SECONDS` sets how often the notification feed is checked. |
| Teams | `backend/aios/protocol/teams_adapter.py` | The same blocks as Adaptive Cards 1.5; approvals reuse the per-person two-step card. |
| Follow-ups | `kernel/supervisor.py`, `SharedGraphState.active_refs` | The newest `event_id`, `chat_id`, `mr_iid`, `issue_iid`, `doc_id`, `waypoint_task_id` and `approval_id` are kept per conversation; "explain the meeting" / "explain that MR" resolve to them. "Today's brief and pending approvals" reads today's calendar and the durable approval queue only. |

Tests: `eval/test_ui_blocks.py`, `eval/test_meeting_brief.py`.

## 9. Phase 5: self-improving loop

| Part | Where | What it does |
|---|---|---|
| Edit before approving | `gate.revise`, `/api/aios/approvals/revise`, review card "Edit" | The requester edits the wording (title, body, …) of a staged change; it is previewed again and must be reviewed again. |
| Fast loop | `backend/aios/improvement/fast_loop.py` | Captures edits to staged changes, Studio edits, and Code Mode recoveries (async queue; SQS / EventBridge in production). Style and format go to the person's Living Memory via `consolidator.learn`; recovery patterns become `pending_review` candidate skills that only `promote(..., confirm=True)` turns into a team skill. Procedural memory is never written. |
| Deep loop | `backend/aios/improvement/trajectory_exporter.py` | Records verified routing decisions, agent handoffs, successful Code Mode scripts and approved changes; exports SFT + RLVR JSONL after deterministic scrubbing (`improvement/scrub.py`) and drops any trajectory a leak detector still flags. People are pseudonymized per export. |

Tests: `eval/test_improvement.py`.

## 10. Operational intelligence layers

All eight run in-process with no Docker and no network. Each one switches to its production backend through environment
variables (see `.env.example`). The local Python environment is `.venv` (Python 3.12), because `cedarpy` and Docling's
native dependencies don't yet ship wheels for newer Python versions.

| Layer | Module | Local | Production |
|---|---|---|---|
| 1. Per-app MCP servers | `backend/aios/mcp/` (FastMCP 4): `mcp_teams`, `mcp_calendar_mail`, `mcp_sharepoint`, `mcp_github`, `mcp_gitlab`, `mcp_waypoint` | STDIO, or `--http PORT` on 127.0.0.1 | streamable HTTP behind the API |
| 2. Contracts | `backend/aios/contracts/` (Pydantic v2, Pydantic AI) | strict tool inputs, typed node in/out, DI, deterministic entity correlation | Pydantic AI typed extraction only when the router picks a model |
| 3. Document parsing | `backend/aios/docparse/` (Docling) | layout, tables, formulas, OCR, page and box provenance | same, with an offline model copy (`COSMO_DOCLING_MODELS`) |
| 4. Temporal graph | `backend/aios/memory/temporal_graph.py` | bi-temporal facts in the memory store (SQLite) | Aurora PostgreSQL + pgvector; Graphiti on Neptune / Neo4j / FalkorDB (`COSMO_GRAPH_URI`) |
| 5. Durable approvals | `backend/aios/kernel/durable/` | SQLite run table + LangGraph checkpoint | Temporal (`temporal_worker.py`) or Step Functions (`infra/aws/approval_wait.asl.json`) |
| 6. Policy | `backend/aios/policy/` (Cedar + OpenFGA model) | cedarpy in-process + local relationship evaluator | OpenFGA store (`OPENFGA_API_URL`) |
| 7. Tracing | `backend/aios/observability/` (OpenTelemetry, OpenInference attributes) | JSONL under `state/traces` | OTLP/HTTP to Langfuse, Phoenix or Opik |
| 8. Agent2Agent | `backend/aios/protocol/a2a.py` (a2a-sdk 1.x) | signed Agent Card, JSON-RPC `/a2a` | same, on the public URL |

**Every door uses one gate.** Chat, Code Mode, FastMCP and A2A callbacks all reach `gate.invoke`. That gate:

- runs the Cedar decision;
- logs it with its policy ID in the audit chain and on the `authz.check` span;
- runs the tool or stages the change.

**Fail-closed rules.** These Cedar policies deny the call: `cosmo.forbid.cross-user`, `cosmo.forbid.missing-credential`, `cosmo.forbid.no-relationship` and `cosmo.forbid.level-mismatch`. An error while evaluating them also denies (`cosmo.fail-closed`).

- A read needs a live credential for its app. The tool then checks its exact scopes and names any missing permission in plain words.
- Draft and change tools need the tool itself to be granted.

**Approvals survive restarts.** A staged change pauses at the review graph's `interrupt()`. Its wait is recorded as a durable run with a deadline (7 days by default, or the approval's own expiry). After a restart, `durable.recover()` finds it again. Inspect Diff → Approve & Commit, with its idempotency key, still runs in the person's own signed-in request. The durable backends never hold user credentials.

**Facts are invalidated, never deleted.** Living Memory and Connected Context writes are mirrored into the temporal graph. There, a newer value closes the older one (`invalid_at`, `expired_at`) and links to the episode that asserted it. Retrieval fuses full-text, vector and graph results. Procedural Memory (`pm_*`) is a separate store.

**A2A never forwards credentials.** An outbound delegation needs four things:

- an approved peer (`COSMO_A2A_PEERS`);
- the person's own consent (a `delegator` relationship);
- a verified signed peer card;
- no Restricted content.

It sends a 5-minute grant (ES256, audience-bound, scoped, pseudonymous subject). It never sends a user, Microsoft, GitHub, GitLab or WayPoint token. A peer calling back can use only the READ tools named in its grant, and every call goes through the gate.

**Deterministic mode.** With `COSMO_LLM=off`, every model call is refused. FastMCP calls, Code Mode, Docling, policy checks and kernel handoffs still work end to end. `eval/test_ops_intelligence.py` proves the six properties above, and `COSMO_SKIP_DOCLING=1` skips the slow parse.
