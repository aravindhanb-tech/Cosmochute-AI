# Cosmo Model OS loop, shared session state, Git layer and live notifications

Cosmo Model is our own fine-tuned small open-weight model (a compact model that fits a single local or VPC GPU, or CPU). It runs the OS loop end to end. Deterministic Python
still does everything that must be exact: execution, permissions, verification and two-step write approvals.
There is no grammar clean-up stage and no spoken output. The mic transcribes, and the text goes straight into the loop.

## The loop (one chat turn)

1. **Observe.** The router loads the conversation's **shared session state**: the meetings, threads, PRs, MRs,
   issues, pipelines, WayPoint items and documents the conversation is about. It also loads recalled
   procedural memory.
2. **Decide.**
   - Explicit rules go first (an ID, "my meetings", "open MRs").
   - Otherwise Cosmo Model returns a JSON decision `{mode, calls, reply, focus_refs, confidence}`.
     The mode is one of chat / live / rag / ontology / chain / clarify.
   - `cosmo.validate` checks the decision against the schema, the person's usable tools and each tool's argument schema.
     It rejects WRITE tools, DRAFT unless the person asked for it, tools in chat mode, and non-document tools in rag mode.
   - With no model, or an invalid decision, a follow-up is resolved deterministically from the session state.
3. **Act and synthesize.** Every call goes through the inter-agent bus and the tool gate under the person's own
   credentials. Live answers render inline. Document answers are grounded and cite sources. WRITE only stages a
   Review and Approve card.
4. **Remember.** The turn's results update the session state. If learning is on, a scrubbed turn record goes to
   `aios_turns` for training.

A follow-up such as "Explain inmo detail?", "the second one" or "who attended the thermal one" resolves against
the focused items. It never falls through to the document search.

## Files

| Area | File |
|---|---|
| Session state + follow-ups | `backend/aios/session_state.py` |
| Cosmo Model decision + validator | `backend/aios/slm/cosmo.py`, runtime `backend/aios/slm/runtime.py` |
| Loop wiring | `backend/aios/router.py` (load/save state), `backend/aios/agent.py` (`_decide`, renderers) |
| Meeting details (body, agenda, attendees, files, meeting chat) | `m365_tools.calendar_meeting_detail` |
| Usable tools from live credentials | `backend/aios/capabilities.py` |
| GitLab connector | `backend/connectors/gitlab_client.py` |
| Unified Git tools (GitLab + `git.changes`) | `backend/aios/git_tools.py` |
| Live notifications | `backend/aios/notifications.py`; `GET /api/aios/notifications`; `POST /webhooks/gitlab` |
| Training | `backend/aios/training/{export,rewards,finetune,eval_gate}.py` |
| Voice (mic only) | `backend/aios/voice/adapters.py`; `frontend/src/components/VoiceControls.tsx` |

## Permissions (from live credentials only)

- **Microsoft 365** (Teams, Calendar, SharePoint) is READ only. Only the parts the delegated token's scopes allow
  are offered. A missing scope is skipped quietly. There are no Microsoft write tools or write UI.
- **GitHub**
  - READ with read access.
  - DRAFT (a `cosmo-fix/*` branch, a commit and a draft PR) and WRITE (merge) when GitHub grants push.
- **GitLab**
  - READ with Reporter.
  - DRAFT (a `cosmo-fix/*` branch and a `Draft:` MR) and WRITE (merge) with Developer.
  - GitLab enforces protected branches.
- **WRITE** is always Inspect Diff → Approve and Commit on the card, with an idempotency key. The SHA is pinned at
  review time, and the approval is rejected if the target changed.
- There are no role maps and no `COSMO_ROLE_ASSIGNMENTS`.

## Model routing

| Data class | Where the decision runs |
|---|---|
| Internal (general) | Cosmo Model when configured. A low-confidence decision may escalate to Bedrock (`COSMO_MODEL_ESCALATE_BELOW`). |
| Restricted / export-controlled | Cosmo Model or deterministic only. Never Bedrock. |

Sync-and-Index RAG stays separate from live calls. RAG keeps:
- pre-retrieval ACL filtering;
- reranking;
- citation validation;
- clean "I don't know" refusals.

## Settings

See `.env.example`:
- `COSMO_MODEL_*` (provider, endpoint, name, key, timeout, escalation)
- `GITLAB_*`
- `COSMO_STT_PROVIDER`
- `COSMO_NOTIFY_*`

The legacy `COSMO_SLM_*` names still work as fallbacks.

## Training (closed loop)

```powershell
python -m backend.aios.training.export
python -m backend.aios.training.finetune sft  --dataset state/training/datasets/<version> --base-model <small base model> --out runs/sft1 --qlora
python -m backend.aios.training.finetune grpo --dataset state/training/datasets/<version> --base-model <same> --init-adapter runs/sft1 --out runs/grpo1
python -m backend.aios.training.eval_gate --candidate <served name> --provider vllm --endpoint <vpc endpoint>/v1 --tasks runs/grpo1/held_out_rlvr.jsonl --promote
```

**Export:**
- Writes multi-turn trajectories grouped by conversation:
  - stateful follow-ups;
  - tool / RAG / ontology choice;
  - procedure reuse;
  - grounded citations;
  - clean refusals.
- Scrubbing: titles become `{title_n}` placeholders, people's names are dropped, and any row with an email, token,
  URL, path or long ID is rejected.
- Nothing is exported while learning is off.

**Rewards** (deterministic):
- schema validity
- tool accuracy (greetings must use zero tools)
- state continuity
- citation verification
- exit-code pass
- RBAC compliance
- zero unauthorized writes

Schema validity, RBAC compliance and zero unauthorized writes are hard gates: a zero on any of them zeroes the total.

**Promotion:**
- A checkpoint is promoted only after it passes the golden suite (`eval/run_golden.py`) and the held-out
  OS-loop tasks.
- `--skip-golden` can never promote.

## Deployment

- Locally: zero Docker is required (stdlib server, SQLite).
- On AWS: the same modules run in Lambda / Step Functions, with Aurora pgvector for the index and Bedrock for
  Internal-data escalation.
- Cosmo Model is served from a VPC OpenAI-compatible / vLLM endpoint.
- GitHub and GitLab webhooks post to `/webhooks/github` and `/webhooks/gitlab`. Signatures are verified, and
  unsigned events are rejected.
