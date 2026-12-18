"""Full-screen Cosmo (Textual): conversation on the left, approvals and review on the right, live updates as toasts."""

from __future__ import annotations

import threading
from functools import partial

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.command import Hit, Hits, Provider
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Footer, Header, Input, Label, ListItem, ListView, Static

from cosmo_cli import config, render
from cosmo_cli.api import Client, CosmoError


class CosmoCommands(Provider):
    """Ctrl+P / Ctrl+K: Cosmo actions in the command palette."""

    async def search(self, query: str) -> Hits:
        app = self.app
        assert isinstance(app, CosmoTUI)
        actions = [
            ("Today's brief and pending approvals", app.action_brief),
            ("Refresh approvals", app.action_refresh),
            ("New conversation", app.action_new),
            ("Recent Teams messages", partial(app.ask, "Show my recent Teams messages")),
            ("Open GitLab merge requests", partial(app.ask, "List open GitLab merge requests")),
            ("Recent WayPoint changes", partial(app.ask, "What changed recently in WayPoint?")),
        ]
        m = self.matcher(query)
        for label, fn in actions:
            if (score := m.match(label)) > 0:
                yield Hit(score, m.highlight(label), fn, help="Cosmo")
        if query.strip():
            yield Hit(0.1, f"Ask Cosmo: {query.strip()}", partial(app.ask, query.strip()), help="Enter to ask")


class ApprovalItem(ListItem):
    def __init__(self, row: dict):
        super().__init__(Label(f"{row.get('title') or row['tool']}\n[dim]{row.get('target') or ''}[/dim]"))
        self.approval_id = row["approval_id"]


class Turn(Static):
    DEFAULT_CSS = "Turn { margin: 0 0 1 0; }"
    shown: object = None

    def show(self, renderable: object) -> None:
        self.shown = renderable
        self.update(renderable)  # type: ignore[arg-type]


def plain(renderable: object, width: int = 140) -> str:
    """What a renderable says, as plain text (for transcripts and tests)."""
    import io

    from rich.console import Console

    c = Console(width=width, file=io.StringIO(), record=True, color_system=None)
    c.print(renderable)
    return c.export_text()


class CosmoTUI(App):
    TITLE = "Cosmo"
    COMMANDS = App.COMMANDS | {CosmoCommands}
    CSS = """
    #main { height: 1fr; }
    #left { width: 2fr; }
    #right { width: 1fr; min-width: 40; border-left: solid $panel-lighten-2; padding: 0 1; }
    #log { height: 1fr; padding: 0 1; }
    #prompt { dock: bottom; }
    .you { color: $text; background: $boost; padding: 0 1; margin: 1 0 0 0; text-style: bold; }
    #approvals { height: auto; max-height: 12; }
    #review { height: 1fr; }
    #review-actions { height: auto; }
    #review-actions Button { margin-right: 1; }
    .hidden { display: none; }
    """
    BINDINGS = [
        Binding("ctrl+k", "command_palette", "Commands"),
        Binding("ctrl+b", "brief", "Brief"),
        Binding("ctrl+r", "refresh", "Approvals"),
        Binding("ctrl+n", "new", "New conversation"),
        Binding("ctrl+q", "quit", "Quit"),
    ]

    def __init__(self, client: Client, alerts: bool = True):
        super().__init__()
        self.client = client
        self.thread_id: str | None = config.load_state().get("thread_id")
        self.rows: list[dict] = []
        self.current: dict | None = None
        self.inspected: dict | None = None
        self.stop = threading.Event()
        self.alerts = alerts
        self.live = "connecting"
        self.review_shown: object = None

    # ------------------------------------------------------------ layout

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="main"):
            with Vertical(id="left"):
                yield VerticalScroll(Static(Text("Ask about your meetings, Teams, GitLab, WayPoint or released documents.\n"
                                                 "Ctrl+B brief · Ctrl+K commands · changes always wait for your approval.", style="dim")),
                                     id="log")
                yield Input(placeholder="Ask Cosmo…", id="prompt")
            with Vertical(id="right"):
                yield Label("Waiting for your review", id="approvals-title")
                yield ListView(id="approvals")
                with VerticalScroll(id="review"):
                    yield Static("", id="review-body")
                    with Horizontal(id="review-actions", classes="hidden"):
                        yield Button("Inspect Diff", id="inspect", variant="primary")
                        yield Button("Approve & Commit", id="commit", variant="success", classes="hidden")
                        yield Button("Dismiss", id="dismiss")
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = self.client.session.name if self.client.session else ""
        self.query_one("#prompt", Input).focus()
        self.load_approvals()
        self.listen()

    def on_unmount(self) -> None:
        self.stop.set()

    # ------------------------------------------------------------ conversation

    def ask(self, message: str) -> None:
        log = self.query_one("#log", VerticalScroll)
        log.mount(Static(message, classes="you"))
        pending = Turn(Text("Working on it…", style="dim italic"))
        log.mount(pending)
        log.scroll_end(animate=False)
        self.run_turn(message, pending)

    @work(thread=True, group="turns")
    def run_turn(self, message: str, target: Turn) -> None:
        try:
            t = self.client.turn(message, self.thread_id)
        except CosmoError as e:
            self.call_from_thread(target.show, Text(str(e), style="red"))
            return
        self.thread_id = t.get("thread_id") or self.thread_id
        config.save_state(thread_id=self.thread_id)
        self.call_from_thread(self._show_turn, target, t)

    def _show_turn(self, target: Turn, t: dict) -> None:
        target.show(render.turn(t))
        self.query_one("#log", VerticalScroll).scroll_end(animate=False)
        if t.get("pending_approval"):
            self.load_approvals(select=t["pending_approval"]["approval_id"])

    @on(Input.Submitted, "#prompt")
    def submitted(self, e: Input.Submitted) -> None:
        if e.value.strip():
            self.ask(e.value.strip())
        e.input.value = ""

    def action_brief(self) -> None:
        self.thread_id = None
        self.ask("Summarize today's brief and pending approvals")

    def action_new(self) -> None:
        self.thread_id = None
        config.save_state(thread_id=None)
        self.query_one("#log", VerticalScroll).remove_children()
        self.notify("New conversation started.")

    # ------------------------------------------------------------ approvals

    def action_refresh(self) -> None:
        self.load_approvals()

    @work(thread=True, group="approvals", exclusive=True)
    def load_approvals(self, select: str | None = None) -> None:
        try:
            rows = self.client.approvals()
        except CosmoError as e:
            self.call_from_thread(self.notify, str(e), severity="error")
            return
        self.call_from_thread(self._show_approvals, rows, select)

    def _show_approvals(self, rows: list[dict], select: str | None) -> None:
        self.rows = rows
        lv = self.query_one("#approvals", ListView)
        lv.clear()
        lv.extend(ApprovalItem(r) for r in rows)
        self.query_one("#approvals-title", Label).update(f"Waiting for your review ({len(rows)})" if rows else "No pending approvals")
        if select and any(r["approval_id"] == select for r in rows):
            self._review(next(r for r in rows if r["approval_id"] == select))
        elif self.current and not any(r["approval_id"] == self.current["approval_id"] for r in rows) and not self.inspected:
            self._review(None)

    @on(ListView.Selected, "#approvals")
    def picked(self, e: ListView.Selected) -> None:
        aid = getattr(e.item, "approval_id", "")
        self._review(next((r for r in self.rows if r["approval_id"] == aid), None))

    def _set_review(self, renderable: object) -> None:
        self.review_shown = renderable
        self.query_one("#review-body", Static).update(renderable)  # type: ignore[arg-type]

    def transcript(self) -> str:
        return "\n".join(plain(w.shown) if isinstance(w, Turn) and w.shown is not None else plain(w.render())
                         for w in self.query("#log Static"))

    def _review(self, row: dict | None, note: str = "") -> None:
        self.current, self.inspected = row, None
        actions = self.query_one("#review-actions")
        if not row:
            self._set_review(Text(note or "Pick a change to review.", style="dim"))
            actions.add_class("hidden")
            return
        self._set_review(render.approval_diff({**row, "summary": row.get("summary") or []}, with_diff=False))
        actions.remove_class("hidden")
        self.query_one("#inspect", Button).remove_class("hidden")
        self.query_one("#commit", Button).add_class("hidden")

    @on(Button.Pressed, "#inspect")
    def press_inspect(self) -> None:
        if self.current:
            self.do_inspect(self.current["approval_id"])

    @work(thread=True, group="review", exclusive=True)
    def do_inspect(self, approval_id: str) -> None:
        try:
            d = self.client.inspect(approval_id)
        except CosmoError as e:
            self.call_from_thread(self.notify, str(e), severity="error")
            return
        self.call_from_thread(self._show_diff, d)

    def _show_diff(self, d: dict) -> None:
        self.inspected = d
        self._set_review(render.approval_diff({**d, "summary": d.get("summary") or []}, with_diff=True))
        self.query_one("#inspect", Button).add_class("hidden")
        self.query_one("#commit", Button).remove_class("hidden")
        self.query_one("#commit", Button).focus()

    @on(Button.Pressed, "#commit")
    def press_commit(self) -> None:
        if self.current and self.inspected:
            self.query_one("#commit", Button).disabled = True
            self.do_commit(self.current["approval_id"], str(self.inspected.get("idem_key") or self.current.get("idem_key") or ""),
                           str(self.inspected.get("diff_hash") or ""))

    @work(thread=True, group="review", exclusive=True)
    def do_commit(self, approval_id: str, idem: str, diff_hash: str) -> None:
        try:
            r = self.client.commit(approval_id, idem, diff_hash)
            note = ("Done. " + ("It was already made; nothing was sent again." if r.get("deduplicated") else "The change was made.")
                    if r.get("status") == "committed" else f"Finished with status: {r.get('status')}.")
        except CosmoError as e:
            note = str(e)
        self.call_from_thread(self._after_decision, note)

    @on(Button.Pressed, "#dismiss")
    def press_dismiss(self) -> None:
        if self.current:
            self.do_dismiss(self.current["approval_id"])

    @work(thread=True, group="review", exclusive=True)
    def do_dismiss(self, approval_id: str) -> None:
        try:
            self.client.dismiss(approval_id)
            note = "Dismissed. Nothing was sent."
        except CosmoError as e:
            note = str(e)
        self.call_from_thread(self._after_decision, note)

    def _after_decision(self, note: str) -> None:
        self.query_one("#commit", Button).disabled = False
        self.inspected = None
        self._review(None, note)
        self.load_approvals()

    # ------------------------------------------------------------ live updates

    @work(thread=True, group="stream", exclusive=True)
    def listen(self) -> None:
        own = Client(self.client.api, self.client.session)   # its own connection, its own thread
        try:
            for ev in own.stream(self.stop, alerts=self.alerts):
                self.call_from_thread(self._event, ev)
        except CosmoError as e:
            self.call_from_thread(self.notify, str(e), severity="warning")
        finally:
            own.close()

    def _event(self, ev: dict) -> None:
        kind = ev.get("event")
        if kind == "approval_pending":
            self.notify(ev.get("title", ""), title="Waiting for your review", severity="warning", timeout=8)
            self.load_approvals()
        elif kind == "approval_committed":
            self.notify(ev.get("title", ""), title="Change made" if ev.get("status") == "committed" else f"Change {ev.get('status')}")
            self.load_approvals()
        elif kind == "workflow_alert":
            self.notify(ev.get("detail") or "", title=f"{ev.get('app')}: {ev.get('title')}", severity="warning" if ev.get("urgent") else "information")
