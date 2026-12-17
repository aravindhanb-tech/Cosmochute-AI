"""cosmo: brief, ask, approvals and a full-screen TUI, from the terminal."""

from __future__ import annotations

import json
import sys
from typing import Annotated, NoReturn, Optional

import typer
from rich.console import Console

from cosmo_cli import auth, config, render
from cosmo_cli.api import Client, CosmoError

app = typer.Typer(help="Cosmo in the terminal. Changes always wait for your approval.", no_args_is_help=True,
                  add_completion=False, rich_markup_mode="rich")
approvals_app = typer.Typer(help="Changes waiting for your review: list, review (Inspect Diff -> Approve & Commit), dismiss.",
                            invoke_without_command=True)
app.add_typer(approvals_app, name="approvals")
out = Console()
err = Console(stderr=True)

ApiOpt = Annotated[Optional[str], typer.Option("--api", help="Cosmo backend URL (default: COSMO_API_URL or http://127.0.0.1:8010).")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Print the raw TurnResponse JSON (for scripts).")]


def _fail(msg: str, code: int = 1) -> NoReturn:
    err.print(f"[red]{msg}[/red]")
    raise typer.Exit(code)


def _client(api: str | None, need_session: bool = True) -> Client:
    s = auth.load()
    if need_session and not s:
        _fail("You're not signed in. Run `cosmo login` first.", 2)
    return Client(config.api_url(api), s)


def _run_turn(c: Client, message: str, thread: str | None, as_json: bool, scope: str = "all") -> dict:
    try:
        with out.status("Working on it…", spinner="dots") if not as_json else _nullcontext():
            t = c.turn(message, thread, scope)
    except CosmoError as e:
        _fail(str(e))
    config.save_state(thread_id=t.get("thread_id"))
    if as_json:
        sys.stdout.write(json.dumps(t, indent=2, ensure_ascii=False) + "\n")
    else:
        out.print(render.turn(t))
    return t


class _nullcontext:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *a: object) -> None:
        return None


# ---------------------------------------------------------------- sign-in

@app.command()
def login(
    api: ApiOpt = None,
    code: Annotated[Optional[str], typer.Option(help="Finish sign-in with a one-time code instead of the browser flow.")] = None,
    no_browser: Annotated[bool, typer.Option("--no-browser", help="Print the sign-in link instead of opening a browser.")] = False,
    timeout: Annotated[float, typer.Option(help="Seconds to wait for Microsoft sign-in.")] = 300.0,
) -> None:
    """Sign in with your Microsoft work account. The session is kept in the OS keyring."""
    base = config.api_url(api)
    c = Client(base, None)
    try:
        if not code:
            def show(url: str) -> None:
                out.print("Sign in with Microsoft" + (" in the browser window that just opened." if not no_browser else ":"))
                out.print(f"[link={url}]{url}[/link]", soft_wrap=True)
                out.print("[dim]Waiting for sign-in to finish…[/dim]")

            code = auth.browser_login(base, config.login_port(), timeout, not no_browser, show)
        s = c.exchange(code)
    except (CosmoError, PermissionError, TimeoutError) as e:
        _fail(str(e))
    except OSError as e:
        _fail(f"Couldn't listen for the sign-in redirect on port {config.login_port()} ({e}). Set COSMO_CLI_LOGIN_PORT to a free port "
              "that the backend allowlists in COSMO_APP_ORIGINS.")
    auth.save(s)
    if api:
        config.save_state(api_url=base)
    out.print(f"[green]Signed in[/green] as [bold]{s.name}[/bold]. Your session is in the OS keyring.")


@app.command()
def logout(api: ApiOpt = None) -> None:
    """Sign out here and on the Cosmo server."""
    s = auth.load()
    if s:
        Client(config.api_url(api), s).sign_out()
    auth.clear()
    config.save_state(thread_id=None)
    out.print("Signed out.")


@app.command()
def whoami() -> None:
    """Who you're signed in as."""
    s = auth.load()
    if not s:
        _fail("You're not signed in. Run `cosmo login`.", 2)
    out.print(f"[bold]{s.name}[/bold]" + (f" · {s.user['role']}" if s.user.get("role") else "") + f"  [dim]{config.api_url()}[/dim]")


# ---------------------------------------------------------------- turns

@app.command()
def brief(api: ApiOpt = None, as_json: JsonOpt = False) -> None:
    """Today's meetings and the changes waiting for your review. Starts a new conversation."""
    _run_turn(_client(api), "Summarize today's brief and pending approvals", None, as_json)


@app.command()
def ask(
    message: Annotated[list[str], typer.Argument(help="What to ask. Quotes are optional.")],
    api: ApiOpt = None,
    new: Annotated[bool, typer.Option("--new", help="Start a new conversation instead of continuing the last one.")] = False,
    thread: Annotated[Optional[str], typer.Option(help="Continue a specific conversation.")] = None,
    scope: Annotated[str, typer.Option(help="all, calendar, teams, documents, gitlab or waypoint.")] = "all",
    as_json: JsonOpt = False,
) -> None:
    """Ask Cosmo. Continues the last conversation, so follow-ups like "what about the meeting?" work."""
    tid = None if new else (thread or config.load_state().get("thread_id"))
    _run_turn(_client(api), " ".join(message), tid, as_json, scope)


# ---------------------------------------------------------------- approvals

@approvals_app.callback()
def approvals_list(ctx: typer.Context, api: ApiOpt = None, as_json: JsonOpt = False) -> None:
    """List the changes waiting for your review."""
    if ctx.invoked_subcommand:
        return
    try:
        rows = _client(api).approvals()
    except CosmoError as e:
        _fail(str(e))
    if as_json:
        sys.stdout.write(json.dumps(rows, indent=2) + "\n")
        return
    if not rows:
        out.print("No pending approvals. Nothing is waiting for your review.")
        return
    from rich.table import Table

    t = Table(title=f"{len(rows)} waiting for your review", title_justify="left")
    t.add_column("ID", no_wrap=True)
    t.add_column("Change")
    t.add_column("Target")
    t.add_column("Expires", no_wrap=True)
    for r in rows:
        t.add_row(r["approval_id"], r.get("title") or r.get("tool", ""), r.get("target") or "", f"{max(1, round((r.get('expires_in') or 0) / 60))} min")
    out.print(t)
    out.print("[dim]Review one with: cosmo approvals review <ID>[/dim]")


@approvals_app.command("review")
def approvals_review(approval_id: str, api: ApiOpt = None) -> None:
    """Inspect Diff, then Approve & Commit after you confirm. A retry never makes the change twice."""
    c = _client(api)
    try:
        row = next((r for r in c.approvals() if r["approval_id"] == approval_id), None)
        if not row:
            _fail("That change isn't waiting for review (already decided, expired, or not yours).")
        d = c.inspect(approval_id)
    except CosmoError as e:
        _fail(str(e))
    block = {"approval_id": approval_id, "title": d.get("title") or row.get("title"), "target": d.get("target") or "",
             "summary": d.get("summary") or [], "warnings": d.get("warnings") or [], "diff": d.get("diff") or "",
             "diff_hash": d.get("diff_hash") or ""}
    out.print("[bold]Step 1 of 2 · Inspect Diff[/bold]")
    out.print(render.approval_diff(block, with_diff=True))
    try:
        ok = typer.confirm("Step 2 of 2 · Approve & Commit this exact change?", default=False)
    except typer.Abort:
        ok = False
    if not ok:
        out.print("Not approved. Nothing was sent; the change is still waiting for review.")
        raise typer.Exit(0)
    try:
        r = c.commit(approval_id, str(d.get("idem_key") or row.get("idem_key") or ""), block["diff_hash"])
    except CosmoError as e:
        _fail(str(e))
    if r.get("status") == "committed":
        out.print("[green]Done.[/green] " + ("It was already made; nothing was sent again." if r.get("deduplicated") else "The change was made."))
    else:
        _fail(f"Finished with status: {r.get('status')}.")


@approvals_app.command("dismiss")
def approvals_dismiss(approval_id: str, api: ApiOpt = None) -> None:
    """Dismiss a change. Nothing is sent."""
    try:
        _client(api).dismiss(approval_id)
    except CosmoError as e:
        _fail(str(e))
    out.print("Dismissed. Nothing was sent.")


# ---------------------------------------------------------------- TUI

@app.command()
def tui(api: ApiOpt = None) -> None:
    """Full-screen Cosmo: conversation, approvals and live updates."""
    from cosmo_cli.tui import CosmoTUI

    s = auth.load()
    if not s:
        _fail("You're not signed in. Run `cosmo login` first.", 2)
    CosmoTUI(Client(config.api_url(api), s)).run()


def main() -> None:
    for stream in (sys.stdout, sys.stderr):   # piped output on Windows defaults to a legacy code page
        if not stream.isatty() and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    app()


if __name__ == "__main__":
    main()
