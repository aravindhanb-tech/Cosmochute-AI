# Cosmo Workspace

The workspace client: Vite, React and TanStack Router, packaged as a desktop app with Tauri v2. It also runs as a plain browser tab. Everything comes from `@cosmo/sdk`: the client renders the server's `ui_blocks` and doesn't parse prose.

| | |
|---|---|
| **Look** | The same theme, colours, font and layout as the Cosmo Assistant web UI (`frontend/`): sidebar with New chat, Assistant, Approvals, today's chats and the account menu; a slim top bar; a centred chat column; the rounded composer. Light and Dark share the web UI's saved `cosmo-theme` preference. |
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

### Desktop window tests

`npm run test:desktop` drives the real desktop window (Tauri + WebView2) over WebDriver against the same real backend: sign-in, the brief and meeting follow-up, the Inspector, document Sources, Inspect Diff then Approve & Commit exactly once, `Ctrl+K`, `Alt+Space` from a minimized window (pressed system-wide through Windows), the session kept in Windows Credential Manager across an app restart, and sign-out clearing it.

Before the first run, set up once:
- `npm run desktop:test-build`: a debug build that points at the test backend's port.
- `cargo install tauri-driver --locked`.
- `msedgedriver.exe`: its version must match the installed WebView2. Put it under `.tools/<folder>/` (gitignored), or set `COSMO_MSEDGEDRIVER`.

## Using it next to an existing Cosmo Assistant setup

The workspace is another front end for the same Cosmo backend; it doesn't replace the backend or the web UI.
1. Keep your backend (port 8010) and web UI (port 3000) running as you do today.
2. Add the workspace's addresses to the backend's allowed sign-in return addresses, then restart the backend:
   `COSMO_APP_ORIGINS=http://127.0.0.1:1420,http://tauri.localhost`.
   The Microsoft redirect URI itself doesn't change.
3. For the browser version, run `npm run dev` here and open http://127.0.0.1:1420. It proxies `/api` to `COSMO_API_URL`, which defaults to `http://127.0.0.1:8010`.
4. For the desktop version, run `npm run desktop` for the dev window, or `npm run desktop:build` for an installer.
   A packaged desktop app talks to the local backend at `http://127.0.0.1:8010` unless `VITE_COSMO_API_URL` is set when it is built.
