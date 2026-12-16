# Company AI Agentic OS - Cosmochute Engineering & Mission Control

A unified, zero-Docker **Company AI Agentic OS** combining **Comet Lab's** enterprise tool-action & Dual-Horizon Memory model with **Memorable's** 4-layer procedural memory and continuous Step Functions planning—built on **Vercel (Next.js 16 + React 19)** and **AWS Serverless (API Gateway, Lambda, Step Functions, EventBridge, Aurora PostgreSQL + pgvector, Bedrock)**.

Everything shown comes from your connected tools (Microsoft 365, Teams, SharePoint, GitHub, WayPoint). There is no demo data, no sample files and no Cosmo role system.

---

## Architecture Overview

| Layer | Local Zero-Docker Runtime | Production Cloud Deployment |
|---|---|---|
| **Edge Web UI** | Next.js 16 + React 19 (`frontend/`, `http://localhost:3000`) | Vercel Edge + Microsoft Entra ID SSO |
| **Ingress & Event Bus** | Python Serverless HTTP Server (`app.py`, `:8010`) | AWS API Gateway + EventBridge + SQS + Lambda |
| **Planning Harness** | `backend/core/planner_harness.py` | AWS Step Functions (`infra/aws/state_machine.asl.json`) |
| **Dual-Horizon & Graph Store** | SQLite FTS5 + `state/agentic_os.db` (128-dim vector + RLS views) | Amazon Aurora PostgreSQL Serverless v2 + `pgvector` (`infra/aws/schema_aurora_pgvector.sql`) |
| **Stateless Reasoning** | Zero-LLM Checked Replay + optional Gemini / Bedrock | AWS Bedrock (Claude / Nova over PrivateLink) |
| **Direct Tool Connectors** | WayPoint, Teams/SharePoint, GitHub, MCP JSON-RPC | WayPoint API, Microsoft Graph, GitHub REST API + Webhooks, MCP Servers |

---

## Permissions come from your connected tools

Cosmo has no roles of its own. You sign in once with your Microsoft work account (only accounts in `MICROSOFT_ALLOWED_ACCOUNTS`), and every tool decides what you can do with its own permissions:

- **GitHub**: your token's repository permission. Read lets you comment and open issues; triage lets you close or reopen; write lets you merge, re-run workflows and open fix pull requests. GitHub's branch protection and review rules still apply.
- **Microsoft 365 / Teams / SharePoint**: the delegated permissions your tenant admin consented to, plus each site's and channel's own access list.
- **WayPoint**: the connected WayPoint account.

Cosmo still refuses unknown identities and AI-agent sign-offs, records every action in the SHA-256 audit ledger, and asks you to confirm each change after showing a preview.

---

## Quick Start (Docker OR Local)

### Option A — Host Inside Docker (Recommended for Local Hosting)
```bash
docker compose up -d --build
```
Then open **http://localhost:3000**.

### Sign-in
Use **Sign in with Microsoft**. Only accounts listed in `MICROSOFT_ALLOWED_ACCOUNTS` can sign in (see *Microsoft 365 Integration* below). There are no demo accounts, passwords or Cosmo roles: what you can read and change comes from each connected tool (Microsoft Graph delegated permissions and SharePoint/Teams access, your GitHub repository permission, the WayPoint account).

### Option B — Run Locally Without Docker

### 1. Run Backend + Next.js Mission Control UI
```powershell
# Terminal 1 — Start Python serverless backend (port 8010)
pip install -r requirements.txt   # includes cryptography, used to seal Microsoft tokens at rest
python app.py

# Terminal 2 — Start Next.js Vercel Mission Control UI (port 3000)
cd frontend
npm install
npm run dev
```
Or run `./run.ps1` (or double-click `run.bat`) on Windows. Open **http://localhost:3000**.

### 2. CLI
```bash
python backend/cli.py
# or one-shot:
python backend/cli.py --ask "What changed in the last CI run?"
python eval/run_agentic_benchmarks.py
```

---

## Getting started

1. **Sign in** with your Microsoft work account. Teams, SharePoint and your calendar load live from Microsoft Graph.
2. **GitHub**: open the GitHub space to see live pull requests, issues and Actions runs. Use **Diagnose & fix** on a failed run, or **Work on it** on a PR or issue. Every change shows a preview and runs only after you confirm.
3. **Uploads**: upload a STEP model or a document revision. The CAD check uses only values in the file and WayPoint; if something is missing, it says so and stages nothing.
4. **Benchmarks & Audit**: measures your own recorded runs and verifies the SHA-256 audit chain.

---

## Cloud Deployment (AWS + Vercel — Zero Docker)

- **Backend (`infra/aws/`)**:
  1. Apply `infra/aws/schema_aurora_pgvector.sql` to Amazon Aurora PostgreSQL Serverless v2.
  2. Deploy ZIP-packaged Python Lambdas, Step Functions (`state_machine.asl.json`), API Gateway, EventBridge rules, and SQS via AWS SAM:
     ```bash
     sam deploy --template-file infra/aws/template.yaml --guided
     ```
- **Frontend (`frontend/`)**:
  1. Deploy `frontend/` to **Vercel** (`vercel.json`), setting `NEXT_PUBLIC_API_URL` to the SAM `ApiEndpointUrl` output.

---

## Microsoft 365 Integration (delegated, read-only, your account only)

Sign-in is Microsoft Entra ID with the OAuth 2.0 authorization-code flow and PKCE, plus refresh tokens. Every Microsoft Graph v1.0 call runs under the signed-in user's own delegated token. There is no app-only (client-credentials) token in the codebase, and CI fails if one appears.

| Setting | Purpose |
|---|---|
| `MICROSOFT_TENANT_ID` / `MICROSOFT_CLIENT_ID` / `MICROSOFT_CLIENT_SECRET` | Single-tenant app registration. The id_token's tenant, audience, issuer and nonce are checked. |
| `MICROSOFT_REDIRECT_URI` | Must equal the app's *Web* redirect URI (local: `http://localhost:3000/api/auth/callback`). |
| `MICROSOFT_ALLOWED_ACCOUNTS` | Accounts that may sign in (UPN or Entra object id). **Empty = nobody.** |
| `MICROSOFT_LOGIN_SCOPES` | Leave empty. The app then requests `https://graph.microsoft.com/.default`, which returns exactly the delegated permissions IT consented to. |
| `SESSION_SECRET` (`TOKEN_ENCRYPTION_KEY`) | Signs Cosmo session tokens and seals Microsoft tokens at rest with AES-GCM. Without `cryptography`, tokens stay in memory only. |

**What loads (live, by stable Graph ids; nothing configured by id):**
- SharePoint sites → document libraries → folders → files (metadata, text, embedded preview)
- OneDrive recent files and Microsoft Search over files
- Joined Teams → channels → channel files and, if `ChannelMessage.Read.All` is granted, channel posts
- Calendar for the next 7 days, if `Calendars.Read` is granted

A feature whose permission is missing on the token is shown as *Skipped*; it is never faked. Private 1:1 and group chats (`/chats`), other users, mail and calls are blocked by a read-only Graph path allow-list. Author, sender and organizer names are not returned.

**Token handling:**
- Graph tokens never reach the browser, the logs or the audit ledger. The ledger records a hashed account fingerprint only.
- A Microsoft session is bound to the Cosmo session token that started it (claim `msid`), not to a role, so no other sign-in or `?user=` request can use it.
- File content is fetched from Graph's pre-authenticated download URL *without* the bearer token. The `/content` fallback strips the token on any cross-host redirect to SharePoint.

**Digital thread:**
- `@Microsoft 365` answers search your files, open the top results and confirm which passages actually contain the terms. Each source cites `m365:<driveId>:<itemId>`.
- `@Teams` answers list your teams and channels, quote matching channel posts and cite `teams:<teamId>:<channelId>`.
- `@All` answers append related live SharePoint documents.
- Clicking a citation opens the right-hand source viewer: an embedded preview, the checked passages, and links from requirement/CR ids in the file to WayPoint change requests and GitHub PRs/issues.

## GitHub Integration (live data only)

GitHub is the only source-control integration. Everything is read live from the connected account at request time. No repository, owner or token is hard-coded, and there is no sample or simulated fallback: when GitHub is not configured, each view says so.

| Setting | Purpose |
|---|---|
| `GITHUB_TOKEN` | Token for the connected account. Fine-grained PAT scoped to the repo: Metadata R, Contents R, Pull requests R, Issues R/W, Commit statuses R/W, Actions R |
| `GITHUB_REPO` | `owner/name` of the connected repository (inside GitHub Actions, `GITHUB_REPOSITORY` is used automatically) |
| `GITHUB_API_URL` | API base, default `https://api.github.com` (set for GitHub Enterprise) |
| `GITHUB_WEBHOOK_SECRET` | Required to accept `/webhooks/github`; unsigned or mis-signed deliveries are refused |

**API (engineering roles only, fail-closed for others):**
`GET /api/github/status`, `/api/github/pulls`, `/api/github/issues`, `/api/github/actions/runs`, `/api/github/actions/workflows`, `/api/github/activity`, `/api/github/codeowners`. `POST /api/github/pulls/check` runs the deterministic PR checks and posts the `cosmo/thread-check` commit status.

**Webhook:** in the repository, go to *Settings → Webhooks*. Set the payload URL to `https://<backend>/webhooks/github`, the content type to `application/json`, and the secret to `GITHUB_WEBHOOK_SECRET`. Select these events: *Pull requests, Issues, Issue comments, Pushes, Workflow runs, Deployment statuses*.
- Pull request events run the deterministic checks and post `cosmo/thread-check`.
- Workflow-run events appear in the activity feed. Failed runs also raise a Teams card for Systems / AI.

## CI/CD with GitHub Actions

| Workflow | Trigger | What it does |
|---|---|---|
| `.github/workflows/ci.yml` | PR, push to `main`, nightly, manual | Compiles Python, runs GitHub connector tests, verifies no legacy source-control integration code remains, type-checks and builds the frontend, builds both Docker images, and runs the evals (e2e workflows, offline QA, agentic benchmarks). Eval reports are uploaded as artifacts. |
| `.github/workflows/thread-check.yml` | PR opened or updated | Runs the zero-LLM checks against the live PR (secret scan, config format, requirement link, CODEOWNERS) and posts `cosmo/thread-check`. |
| `.github/workflows/deploy.yml` | After **CI succeeds** on `main`, or manual | Publishes images to GHCR. Then deploys the backend with AWS SAM (OIDC, no stored AWS keys) and the frontend to Vercel, each behind the `production` environment. |

**One-time repository setup** (*Settings*):
1. **Environments → `production`**: add required reviewers. This is the human sign-off before every deploy.
2. **Variables**: `AWS_DEPLOY_ROLE_ARN`, `AWS_REGION`, `SAM_STACK_NAME`, `VERCEL_ORG_ID`, `VERCEL_PROJECT_ID`. Each deploy job is skipped until its variables exist.
3. **Secrets**: `COSMO_GITHUB_TOKEN` and `COSMO_GITHUB_WEBHOOK_SECRET`, plus `COSMO_MICROSOFT_CLIENT_SECRET`, `COSMO_MICROSOFT_ALLOWED_ACCOUNTS`, `COSMO_MICROSOFT_WEBHOOK_CLIENT_STATE` and `COSMO_SESSION_SECRET` (all passed to the Lambdas), and `VERCEL_TOKEN`. Variables: also `MICROSOFT_TENANT_ID`, `MICROSOFT_CLIENT_ID`, `MICROSOFT_REDIRECT_URI` and `FRONTEND_URL`. GitHub reserves the `GITHUB_` prefix for secrets, hence the `COSMO_` names.
4. **Branch protection on `main`**: require the `CI` jobs and `cosmo/thread-check` status checks.

