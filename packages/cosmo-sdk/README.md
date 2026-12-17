# @cosmo/sdk

A typed client for the Cosmo backend, shared by the web workspace, the desktop shell and any other TypeScript client.

- **Types** come from `schemas/ui_blocks.schema.json`, which the backend exports from its Pydantic models. Clients render `ui_blocks`; they don't parse prose.
- **Sign-in** uses Microsoft Entra ID with PKCE (S256):
  - Backend sign-in (web): `backendSignInUrl()`, then `completeBackendSignIn(ms_code)`. Microsoft tokens stay sealed on the server.
  - Direct public-client flow (desktop/CLI): `beginEntraSignIn()`, then `completeEntraSignIn(redirectUrl)`, with single-flight refresh.
  - Tokens live only in the `TokenStore` you pass: memory, the tab's `sessionStorage`, or the OS keychain in the desktop shell. They are never kept in `localStorage` or in plain-text files.
- **`sendTurn()`** returns a typed `TurnResponse`:
  - `answer_markdown`
  - `ui_blocks`
  - `tool_run`: the MCP servers and tools that ran
  - `sources`: present only when real documents were read
  - `pending_approval`
- **`subscribeStream()`** delivers live events (`workflow_alert`, `approval_pending`, `approval_committed`, `turn_progress`) over SSE. It reconnects with backoff and resumes from `Last-Event-ID` without losing or repeating events.
- **Approvals** take two steps:
  1. `inspectApproval()` shows the exact diff and its hash.
  2. `commitApproval(checkpointId, idempotencyKey, { confirmedOnScreen, diffHash })` commits it. The commit is idempotent: a retry never makes the change twice. Both steps need an on-screen confirmation, which the server checks too.

```ts
import { CosmoAuth, CosmoClient, blocksOf, sessionStorageStore } from "@cosmo/sdk";

const auth = new CosmoAuth({ baseUrl: import.meta.env.VITE_COSMO_API, store: sessionStorageStore() });
const cosmo = new CosmoClient({ baseUrl: import.meta.env.VITE_COSMO_API, auth });

const turn = await cosmo.sendTurn({ message: "Summarize today's brief and pending approvals" });
for (const m of blocksOf(turn, "daily_brief")[0]?.meetings ?? []) console.log(m.subject, m.start);

const sub = cosmo.subscribeStream({ onApprovalPending: (e) => notify(e.title) });
```

React hooks live in `@cosmo/sdk/react` (`useCosmoSession`, `useCosmoStream`).

## Scripts

| | |
|---|---|
| `npm run gen` | regenerate `src/generated/ui_blocks.ts` after `python -m backend.aios.protocol.ui_blocks` |
| `npm run check:types` | fail if the generated types drift from the schema |
| `npm run test:unit` | PKCE (RFC 7636 vector), SSE parsing, the Entra PKCE flow against a local token endpoint |
| `npm run test:live` | starts the real backend locally (`eval/live/backend_harness.py`, strict sign-in, no Docker, no model calls) and exercises every SDK call over HTTP: sign-in, turns validated against the schema, SSE through a proxy that cuts the connection, Inspect → Approve & Commit with retries counted at the tool |
| `npm test` | all of the above |

The live suite uses the repository's `.venv` Python. Set `COSMO_PYTHON` to use another one.
