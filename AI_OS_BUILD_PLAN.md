# Cosmo Company AI OS: build plan (v1)

This plan builds on the existing `cosmo-assistant-demo` backend. It reuses the delegated Entra ID OAuth with PKCE (`ms_oauth.py`), the Graph allow-list, the GitHub connectors, the WayPoint client, the SHA-256 audit ledger (`store.append_audit`) and the two-step `actions.py` previews. The new OS layer is `backend/aios/`. Each module in it is plain Python, so it maps one-to-one onto a Lambda or Step Functions state.

## What already existed (inspection)

| Area | State before v1 | Gap |
|---|---|---|
| Identity | Delegated PKCE and refresh, an allow-list in `MICROSOFT_ALLOWED_ACCOUNTS`, and tokens sealed at rest | Only one principal (`me`) that holds every group. The 4 functional roles were not enforced. |
| Teams | Channel posts only. `/chats` is blocked, and sender names are dropped. | You can't see who messaged or @mentioned you |
| Calendar | `calendarView` without organizer | You can't see who booked a meeting with you |
| SharePoint | Live search and file text | No brief, no revision or section citations, no release status, no index |
| GitHub | PR, issue and run reads, plus `actions.py` previews | No tier model. A fix PR was not a draft. No WayPoint or spec cross-check. |
| Actions | Preview, then a confirm token | No READ/DRAFT/WRITE classification, and WRITE needed only one step |
| MCP | `/api/mcp` was **public**, and the actor came from the request body | An identity-spoofing hole |
| Ontology | ID regex links computed at read time | No persisted object or link graph, and no impact query |

## Build steps

### Phase 1: foundation (implemented in this pass)
1. **`aios/identity.py` + `aios/acl.py`** (revised): no Cosmo roles and no role assignments. Your identity comes straight from your Entra credentials: the `oid`, tenant, app roles and groups on your token (or `/me/transitiveMemberOf`), plus `/me` jobTitle and department, which are used for context only. Every source enforces its own permission under your delegated token. Index chunks and ontology objects carry access lists copied from the source: SharePoint item permissions, WayPoint project membership and the GitHub repository. Anything that can't be verified is hidden (fail-closed). Entra app roles ending in Read, Draft or Write, if defined, cap the action tiers.
2. **`aios/gate.py`**: the READ/DRAFT/WRITE MCP gate. Every tool is classified in code. Every call runs these checks in order: role, then tier, then provenance (untrusted guard), then the Graph scope check, then the handler, then audit.
   - READ runs straight after the ACL check.
   - DRAFT runs only inside a sandbox validator: a `cosmo-fix/*` branch with a **draft** PR, or a CR or Teams card staged locally.
   - WRITE never runs from `invoke`. It is staged as an approval with a diff hash and an idempotency key. It runs only after **Inspect Diff**, then **Approve & Commit**, by the same human, with a matching hash and an unexpired approval.
3. **`aios/untrusted.py`**: every piece of text from a PDF, a Teams post or a GitHub issue is wrapped and scanned for injection patterns, and the scan's flags are recorded. A DRAFT or WRITE call is refused unless its provenance is `user_intent`, meaning it was parsed from your own chat message. Text read from a tool can never become a tool call.
4. **`aios/model_router.py`**: routes by data class. `restricted`, `export_controlled` and `vendor_pricing` go to `LOCAL_MODEL_ENDPOINT` and never to the cloud. When no local model is configured, the answer is deterministic only.
5. **`aios/ontology.py`**: typed objects (Requirement, SpecDocument, PullRequest, ChangeRequest, Decision) and typed links, stored in SQLite. The same DDL is ready for Aurora. Reconcilers build them from PRs, issues, SharePoint docs, WayPoint requirements and CRs, and Teams decisions. `impact(obj)` walks the graph. `record_revision()` detects changes and emits impact events.
6. **`aios/index.py`**: sync-and-index for SharePoint and WayPoint. Every chunk carries source, revision, release_status, data_class and allowed_groups. Search is hybrid: FTS5 BM25 plus a hashed vector. The ACL and release filter runs in SQL **before** scoring, so drafts and unauthorised files never reach ranking.
7. **`aios/citations.py`**: checks every citation against the passages that were actually retrieved, including the section and quote. With no released support, the reply is a refusal and the question is logged as unanswered.
8. **`aios/skills.py`**: procedural skills, each with an owner and an `expires_at`. Replay is allowed only for verified, unexpired skills.
9. **`aios/workflows.py` + `aios/chat.py`**: unified chat. A deterministic intent router runs *before* the existing planner:
   - Teams: who messaged you, who @mentioned you, recent activity.
   - Calendar: who booked meetings with you.
   - SharePoint brief, with document, revision and section citations.
   - GitHub: list PRs and issues, inspect a PR diff, diagnose an issue or a failed run, and draft a fix PR. Each GitHub workflow cross-checks WayPoint and the specs automatically.
   - Approve flows for WRITE actions.
10. **MCP**: `/api/mcp` is now authenticated. `tools/list` comes from the gate registry, and `tools/call` goes through the gate.
11. **Frontend**: a `GatedActionCard` shows the tier badge, the inspect diff and approve-and-commit for WRITE, and the draft result for DRAFT.

### Phase 2: hardening (next)
12. Separation of duties: require a second approver for WRITE once there is more than one signed-in account.
13. Scheduled index sync as an EventBridge rule that runs the `aios.index.sync_*` Lambda, plus a Graph delta query instead of a full re-crawl.
14. An LLM fix generator behind `model_router`, with output limited to a draft PR. A diff-size cap and test-run evidence go into the PR body.
15. Anchor the audit chain head every hour to S3 Object Lock.
16. Feed the regression eval from thumbs-down answers and unanswered questions (`eval/regression_from_feedback.py`) in nightly CI.

### Phase 3: AWS cutover
17. Swap the store: SQLite becomes Aurora PostgreSQL with pgvector (DDL in `infra/aws/schema_aurora_pgvector.sql`), and the hashed vector becomes Bedrock Titan embeddings.
18. Turn the gate into a Step Functions state machine with these states: `PolicyGate`, then `TierCheck`, then `Sandbox|StageApproval`, then `WaitForApproval` (task token), then `Commit`, then `Audit`.
19. The frontend moves to Amplify Hosting with `NEXT_PUBLIC_API_URL` pointed at API Gateway.

## Environment variables added

| Variable | Purpose |
|---|---|
| `COSMO_RELEASE_FOLDERS` | Folder names whose files count as released (default `Released`) |
| `COSMO_RESTRICTED_MARKERS` | Path or name markers that classify a document as `restricted` (default `Restricted,ITAR,EAR,Export`) |
| `LOCAL_MODEL_ENDPOINT` | The on-prem or local model for Restricted data. When empty, that data gets deterministic answers only. |
| `COSMO_APPROVAL_TTL_SECONDS` | How long a staged WRITE stays approvable (default 900) |

## Graph permissions used (each one is skipped cleanly if missing)
`Chat.ReadBasic` / `Chat.Read` (who messaged you), `ChannelMessage.Read.All` (channel mentions), `Calendars.Read` (bookings), `Files.Read.All` / `Sites.Read.All` (briefs and the index). Write permissions are used only by gated WRITE actions: `ChannelMessage.Send` and `Files.ReadWrite.All`.
