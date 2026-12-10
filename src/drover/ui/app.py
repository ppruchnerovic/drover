"""The drover TUI: a summary line, the agent table and a detail panel.

Data comes from `Collector.refresh()` on a timer (`[refresh] poll_seconds`). The
collector reads files and starts `herdr`, so it runs in a thread and the screen is
drawn before the first data arrives. A second timer redraws the clock and the running
times every second from the rows already in memory.

Nothing here needs a real terminal (no mouse-only actions, no direct terminal writes),
so the app also runs under `textual serve`.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.logging import TextualHandler
from textual.widgets import DataTable, Footer, Input, Static

from drover import fmt, herdr
from drover.collector import Collector
from drover.config import Config, load_config
from drover.herdr import HerdrError
from drover.model import AgentRow
from drover.ui.detail import DetailPanel, agent_detail, idle_detail
from drover.ui.table import FOLD_KEY, STATUS_STYLES, AgentTable, table_lines

log = logging.getLogger(__name__)

SUMMARY_STATUSES = ("working", "blocked", "done", "idle")


def summary_text(rows: list[AgentRow] | None) -> Text:
    """ "drover  ● 1 working  ▲ 0 blocked  ✓ 1 done  · 42 idle"; None = no data yet."""
    text = Text.assemble(("drover", "bold"))
    if rows is None:
        return text.append("  loading…", style="dim")
    counts = Counter(r.status if r.status in SUMMARY_STATUSES else "unknown" for r in rows)
    statuses = (*SUMMARY_STATUSES, "unknown") if counts["unknown"] else SUMMARY_STATUSES
    for status in statuses:
        n = counts[status]
        text.append(
            f"  {fmt.status_symbol(status)} {n} {status}",
            style=STATUS_STYLES[status] if n else "dim",
        )
    return text


class DroverApp(App[None]):
    CSS_PATH = "app.tcss"
    TITLE = "drover"
    BINDINGS = [  # noqa: RUF012
        Binding("i", "toggle_idle", "Idle"),
        Binding("space", "toggle_detail", "Detail"),
        Binding("slash", "filter", "Filter"),
        Binding("r", "refresh_now", "Refresh"),
        Binding("q", "quit", "Quit"),
        Binding("escape", "clear_filter", "Clear filter", show=False),
    ]

    def __init__(
        self,
        collector: Collector | None = None,
        config: Config | None = None,
        clock: Callable[[], datetime] | None = None,
        focus: Callable[[str], None] = herdr.focus,
    ) -> None:
        super().__init__()
        self.config = config or load_config()
        self.collector = collector or Collector(config=self.config)
        self.clock = clock or (lambda: datetime.now(UTC))
        self.focus_pane = focus
        self.rows: list[AgentRow] | None = None  # None until the first refresh
        self.error: str | None = None  # why the last refresh failed
        self.show_idle = False
        self.query = ""
        self._texts: dict[str, Text] = {}  # what the Statics show, by selector
        self._collecting = False
        self._force = False  # the next refresh re-reads idle agents too
        self._again = False  # a forced refresh was asked for during a refresh

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            yield Static(summary_text(None), id="summary")
            yield Static("", id="clock")
        yield Static("", id="error")
        yield AgentTable(id="agents")
        yield DetailPanel(id="detail")
        yield Input(placeholder="filter: words from project, branch, title, model…", id="filter")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(AgentTable).focus()
        self.redraw()
        self.request_refresh()
        self.set_interval(self.config.poll_seconds, self.request_refresh)
        self.set_interval(1.0, self.redraw)

    # Data

    def request_refresh(self, force: bool = False) -> None:
        """Start a refresh unless one is running. A forced one that arrives during a
        refresh runs right after it."""
        self._force = self._force or force
        if self._collecting:
            self._again = self._again or force
            return
        self._collecting = True
        self.run_worker(self._collect(), group="collect", exit_on_error=False)

    async def _collect(self) -> None:
        try:
            while True:
                force, self._force, self._again = self._force, False, False
                try:
                    # In a thread: the collector blocks on herdr and on file reads.
                    self.rows = await asyncio.to_thread(self.collector.refresh, self.clock(), force)
                    self.error = None
                except HerdrError as exc:
                    self.error = f"herdr: {exc}"
                except Exception as exc:  # A bug must be visible, not end the app.
                    log.exception("refresh failed")
                    self.error = f"refresh failed: {exc!r}"
                self.redraw()
                if not self._again:
                    break
        finally:
            self._collecting = False

    # Drawing

    def redraw(self) -> None:
        now = self.clock()
        self._set("#summary", summary_text(self.rows))
        self.query_one("#clock", Static).update(now.astimezone().strftime("%H:%M:%S"))
        error = self.query_one("#error", Static)
        error.set_class(self.error is not None, "shown")
        if self.error is not None:
            kept = " · showing the last data" if self.rows else ""
            retry = f"retrying every {self.config.poll_seconds:g} s"
            self._set("#error", Text(f"{self.error}{kept} · {retry}"))
        self.query_one(AgentTable).show(
            table_lines(self.rows or [], now, self.config, self.show_idle, self.query)
        )
        self._show_detail(now)

    def _set(self, selector: str, text: Text) -> None:
        """Update a Static only when its text changed (this runs every second)."""
        if self._texts.get(selector) != text:
            self._texts[selector] = text
            self.query_one(selector, Static).update(text)

    def _show_detail(self, now: datetime) -> None:
        key = self.query_one(AgentTable).selected_key
        text = None
        if key == FOLD_KEY:
            text = idle_detail(self.rows or [], self.show_idle)
        elif (row := self.selected_row) is not None:
            text = agent_detail(row, now, self.config)
        elif self.rows is None:
            text = Text(" Reading agents…", style="dim")
        self.query_one(DetailPanel).show(text)

    @property
    def selected_row(self) -> AgentRow | None:
        key = self.query_one(AgentTable).selected_key
        return next((r for r in self.rows or [] if r.pane_id == key), None)

    # Events and keys

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self._show_detail(self.clock())

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """Enter on an agent focuses its herdr pane; on the fold line it unfolds."""
        key = event.row_key.value
        if key == FOLD_KEY:
            self.action_toggle_idle()
        elif key:
            self.run_worker(self._focus(key), group="focus", exit_on_error=False)

    async def _focus(self, pane_id: str) -> None:
        try:
            await asyncio.to_thread(self.focus_pane, pane_id)
        except HerdrError as exc:
            self.notify(str(exc), title="Could not focus the pane", severity="error")

    def action_toggle_idle(self) -> None:
        self.show_idle = not self.show_idle
        self.redraw()

    def action_toggle_detail(self) -> None:
        self.query_one(DetailPanel).toggle_class("hidden")

    def action_refresh_now(self) -> None:
        self.request_refresh(force=True)

    def action_filter(self) -> None:
        box = self.query_one("#filter", Input)
        box.add_class("shown")
        box.focus()

    def action_clear_filter(self) -> None:
        box = self.query_one("#filter", Input)
        box.value = ""
        box.remove_class("shown")
        self.query_one(AgentTable).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        self.query = event.value.strip()
        self.redraw()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Enter keeps the filter and goes back to the table."""
        event.input.set_class(bool(self.query), "shown")
        self.query_one(AgentTable).focus()


def run() -> int:
    # Log records go to Textual's devtools console; writing them to stderr would
    # garble the screen.
    logging.basicConfig(level=logging.WARNING, handlers=[TextualHandler()])
    app = DroverApp()
    app.run()
    return app.return_code or 0
