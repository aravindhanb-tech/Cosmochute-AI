# cosmo: Cosmo in the terminal

Typer commands plus a Textual full-screen TUI. They use the same backend contract as the web and desktop workspace (`/api/turn` returns `ui_blocks`, plus `/api/stream` and the approval endpoints). The session lives in the OS keyring (Windows Credential Manager, macOS Keychain, Secret Service) and is never written to disk in plain text.

```powershell
.\.venv\Scripts\python.exe -m pip install -e apps\cli     # installs the `cosmo` command

cosmo login                        # Microsoft sign-in in your browser; returns to this computer
cosmo brief                        # today's meetings + changes waiting for your review (starts a conversation)
cosmo ask what about the meeting   # follow-ups continue the last conversation
cosmo ask --new --json "list open GitLab merge requests"   # the raw TurnResponse, for scripts
cosmo approvals                    # what's waiting for your review
cosmo approvals review <ID>        # Inspect Diff (shows the exact change), then asks: Approve & Commit?
cosmo approvals dismiss <ID>       # nothing is sent
cosmo tui                          # full screen: conversation, approvals pane, live updates
cosmo logout
```

**TUI keys:** `Ctrl+B` brief, `Ctrl+K` commands (or type to ask), `Ctrl+R` refresh approvals, `Ctrl+N` new conversation, `Ctrl+Q` quit. Pick a change on the right, then use **Inspect Diff** and **Approve & Commit**, or **Dismiss**.

## Configuration

| Variable | Default | |
|---|---|---|
| `COSMO_API_URL` | `http://127.0.0.1:8010` | The Cosmo backend. `--api` overrides it per command; after a successful `login --api …` that URL is remembered. |
| `COSMO_CLI_LOGIN_PORT` | `47615` | Loopback port that Microsoft sign-in returns to. The backend must allowlist it: `COSMO_APP_ORIGINS=http://127.0.0.1:47615`. |
| `COSMO_KEYRING_SERVICE` | `cosmo-cli` | Keyring service name |
| `COSMO_CLI_HOME` | the OS app-config folder | Non-secret state only: the API URL and the last conversation id |

## How sign-in works

1. `cosmo login` opens `<api>/api/auth/microsoft/login?return_to=http://127.0.0.1:<port>/`.
2. The backend runs the Entra ID PKCE flow and keeps the Microsoft tokens sealed server-side.
3. The backend redirects to the loopback listener with a one-time code, valid for 5 minutes and usable once.
4. The CLI exchanges the code for a Cosmo session and stores it in the keyring.

The backend redirects only to allowlisted origins. On a machine without a browser, run `cosmo login --no-browser` and open the printed link elsewhere.

Changes always take two steps. `review` shows the exact diff first and commits only after you answer `y`. Piped input with no answer counts as "no". Commits are idempotent, so a retry never makes the change twice.

## Tests

`.venv/Scripts/python.exe eval/live/test_cli_live.py` (32 checks) starts the real Cosmo backend (`eval/live/backend_harness.py`: strict sign-in, Cedar and OpenFGA checks, the agent kernel, durable approvals, SSE; no Docker, no model calls). It then:
- runs `cosmo` as real subprocesses;
- signs in through the real loopback listener;
- stores the session in the real OS keyring under a throwaway service name, removed at the end;
- validates `--json` output against `schemas/ui_blocks.schema.json`;
- counts commits at the tool, to prove a change is made exactly once;
- drives the TUI with Textual's Pilot.
