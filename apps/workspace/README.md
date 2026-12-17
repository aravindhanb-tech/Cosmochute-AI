# Cosmo Workspace

The workspace client: Vite, React and TanStack Router, packaged as a desktop app with Tauri v2. It also runs as a plain browser tab. Everything comes from `@cosmo/sdk`: the client renders the server's `ui_blocks` and doesn't parse prose.

| | |
|---|---|
| **Layout** | Conversation on the left and a resizable **Inspector** drawer on the right. The Inspector shows any block in full, or the change under review. |
| **Blocks** | Daily brief, Meeting Details (RSVPs, recurrence, join link, agenda or an explicit "no agenda" note, related Teams/email context), Teams, GitLab merge requests, WayPoint items, and document excerpts with their tables |
| **ToolRunStrip** | Every answer shows which apps and tools ran, how long each took, and any missing permission |
| **Sources** | Rendered only when the server returns them. The server returns them only for documents that were actually read. |
| **Approvals** | Two steps, both on screen: **Inspect Diff** shows the exact change and its fingerprint, then **Approve & Commit** makes it once (idempotent). **Dismiss** sends nothing. The Approvals page lists everything waiting for review. |
| **Command bar** | `Ctrl/⌘+K` in the window. `Alt+Space` anywhere in the OS (desktop app) brings Cosmo forward. Type to ask, or pick an action. |
| **Live updates** | The SSE stream drives toasts, the Approvals badge and OS notifications (desktop), or browser notifications when enabled. All notifications are silent. |
| **Voice** | Microphone input only. It uses the browser's speech recognition, or records and transcribes on the Cosmo server (`/api/aios/voice/transcribe`). Cosmo never speaks or plays audio. |
| **Session** | Desktop: the OS keychain (Windows Credential Manager, macOS Keychain, Secret Service), via `src-tauri/src/keychain.rs`. Browser: this tab's `sessionStorage`. Never kept in `localStorage` or plain-text files. |

## Run it locally (no Docker)

```powershell
# 1. backend (repository root)
.\.venv\Scripts\python.exe -m backend.server          # http://127.0.0.1:8010

# 2. web app
cd apps\workspace
npm install
npm run dev                                           # http://127.0.0.1:1420, proxies /api to the backend
```

Microsoft sign-in returns to the workspace only if the backend allowlists its origin. Add it to the backend's environment:

```
COSMO_APP_ORIGINS=http://127.0.0.1:1420,http://tauri.localhost
```

Unknown origins fall back to the main UI (`FRONTEND_URL`), so the redirect can never be used to send someone elsewhere.

### Desktop shell (Tauri v2)

Building it needs the Rust toolchain (rustup) and, on Windows, the MSVC C++ Build Tools. WebView2 ships with Windows 11.

```powershell
npm run desktop          # tauri dev: the same app in a native window with keychain, notifications and Alt+Space
npm run desktop:build    # installers under src-tauri/target/release/bundle
```

For a packaged build, set `VITE_COSMO_API_URL` to the backend's URL at build time.

## Tests

`npm test` runs the typecheck and then the real end-to-end suite (`e2e/`). Microsoft Edge drives the app served by Vite. Vite proxies to the real Cosmo HTTP server, started by `eval/live/backend_harness.py` with strict sign-in, the Cedar and OpenFGA checks, the agent kernel, durable approvals and the SSE stream. It needs no Docker and makes no model calls. Only outside services (Microsoft Graph, GitLab, WayPoint, SharePoint, speech-to-text) are replaced with example data.

The suite covers:
- sign-in and its return address
- the brief and the "what about the meeting" follow-up
- the Inspector
- Sources appearing only for documents
- Teams, GitLab and WayPoint blocks
- Inspect Diff, then Approve & Commit, with the commit counted at the tool (exactly once)
- Dismiss, which sends nothing
- the command bar
- microphone-only voice, checked so that nothing is ever played back
- session reload and sign-out

Set `COSMO_E2E_BROWSER=chromium` to use Playwright's own Chromium (after `npx playwright install chromium`).
