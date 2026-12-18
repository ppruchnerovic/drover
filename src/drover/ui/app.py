"""The drover TUI: a summary line, the agent table and a detail panel.

Data comes from `Collector.refresh()` on a timer (`[refresh] poll_seconds`). The
collector reads files and starts `herdr`, so it runs in a thread and the screen is
drawn before the first data arrives. A second timer redraws the clock and the running
times every second from the rows already in memory.

herdr events make status changes show at once: a worker keeps an `events.subscribe`
connection open (status events for every live agent pane, plus pane, tab and workspace
events) and asks for a refresh on every event. It subscribes again when the agent panes
change, and when herdr goes away it retries after every successful poll and every
`poll_seconds`. The poll stays on regardless: it is what picks up the session files of
working agents (context, activity), which herdr sends no events for.

Nothing here needs a real terminal (no mouse-only actions, no direct terminal writes),
so the app also runs under `textual serve`.

`popup=True` (`drover --popup`) is for a herdr popup, which lies over the session and
takes every key until its command exits: enter focuses the agent's pane and then ends
the app, so that the popup closes and the pane is in front, and esc with no filter to
clear ends it too.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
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
from drover.herdr import EventStream, HerdrError
from drover.model import AgentRow
from drover.statusline_cache import prune_statusline_caches
from drover.ui.detail import DetailPanel, agent_detail, idle_detail
from drover.ui.table import FOLD_KEY, STATUS_STYLES, AgentTable, table_lines

log = logging.getLogger(__name__)

SUMMARY_STATUSES = ("working", "blocked", "done", "idle")

OpenEvents = Callable[[Iterable[str]], Awaitable[EventStream]]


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
        events: OpenEvents | None = EventStream.open,
        popup: bool = False,
    ) -> None:
        super().__init__()
        self.popup = popup  # in a herdr popup: enter and esc also close drover
        self.config = config or load_config()
        self.collector = collector or Collector(config=self.config)
        self.clock = clock or (lambda: datetime.now(UTC))
        self.focus_pane = focus
        self.open_events = events  # None: poll only
        self.rows: list[AgentRow] | None = None  # None until the first refresh
        self.error: str | None = None  # why the last refresh failed
        self.show_idle = False
        self.query = ""
        self._texts: dict[str, Text] = {}  # what the Statics show, by selector
        self._collecting = False
        self._force = False  # the next refresh re-reads idle agents too
        self._again = False  # a refresh was asked for during a refresh
        self.events_live = False  # subscribed to herdr's events
        self._watching = False  # the event worker is started
        self._resubscribe = asyncio.Event()  # the agent panes changed, or retry now
        self._subscribed: frozenset[str] = frozenset()  # the panes of the subscription

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            yield Static(summary_text(None), id="summary")
            yield Static("", id="clock")
        yield Static("", id="error")
        yield Static("", id="warning")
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
        """Start a refresh unless one is running; one asked for during a refresh runs
        right after it (once, however many arrive), so that no event is missed."""
        self._force = self._force or force
        if self._collecting:
            self._again = True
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
                    self._check_events()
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

    def _agent_panes(self) -> frozenset[str]:
        return frozenset(r.pane_id for r in self.rows or [])

    def _check_events(self) -> None:
        """After a successful refresh: start the event worker, or have it subscribe
        again when the agent panes changed or it is not connected (herdr is back)."""
        if self.open_events is None:
            return
        if not self._watching:
            self._watching = True
            self.run_worker(self._watch_events(), group="events", exit_on_error=False)
        elif not self.events_live or self._subscribed != self._agent_panes():
            self._resubscribe.set()

    async def _watch_events(self) -> None:
        """Keep a subscription to herdr's events; every event asks for a refresh."""
        assert self.open_events is not None
        while True:
            self._resubscribe.clear()
            panes = self._subscribed = self._agent_panes()
            try:
                stream = await self.open_events(panes)
            except Exception as exc:  # HerdrError; anything else must not end the worker
                log.info("no herdr events: %r", exc)
                self._set_events_live(False)
                await self._wait_resubscribe(self.config.poll_seconds)
                continue
            self._set_events_live(True)
            # What changed between the last snapshot and the subscription.
            self.request_refresh()
            try:
                if await self._read_events(stream):
                    continue  # the panes changed: subscribe again at once
                log.info("herdr closed the event stream")
            except Exception as exc:  # OSError, or ValueError for an overlong line
                log.info("herdr event stream broke: %r", exc)
            finally:
                await stream.aclose()
            # herdr stopped or restarted: show it now rather than at the next poll.
            self._set_events_live(False)
            self.request_refresh()
            await self._wait_resubscribe(self.config.poll_seconds)

    async def _read_events(self, stream: EventStream) -> bool:
        """Ask for a refresh on each event until the stream ends (False) or the
        subscription must change (True)."""
        changed = asyncio.ensure_future(self._resubscribe.wait())
        event: asyncio.Future | None = None
        try:
            while True:
                event = asyncio.ensure_future(anext(stream))
                done, _ = await asyncio.wait({event, changed}, return_when="FIRST_COMPLETED")
                if event not in done:
                    return True
                try:
                    msg = event.result()
                except StopAsyncIteration:
                    return False
                log.debug("herdr event %s", msg.get("event"))
                self.request_refresh()
        finally:
            changed.cancel()
            if event is not None:
                event.cancel()

    async def _wait_resubscribe(self, timeout: float) -> None:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(timeout):
                await self._resubscribe.wait()

    def _set_events_live(self, live: bool) -> None:
        if live != self.events_live:
            self.events_live = live
            self.redraw()

    # Drawing

    def redraw(self) -> None:
        now = self.clock()
        self._set("#summary", summary_text(self.rows))
        self._set("#clock", self._clock_text(now))
        error = self.query_one("#error", Static)
        error.set_class(self.error is not None, "shown")
        if self.error is not None:
            kept = " · showing the last data" if self.rows else ""
            retry = f"retrying every {self.config.poll_seconds:g} s"
            self._set("#error", Text(f"{self.error}{kept} · {retry}"))
        warning = self.collector.warning
        self.query_one("#warning", Static).set_class(warning is not None, "shown")
        if warning is not None:
            self._set("#warning", Text(warning))
        self.query_one(AgentTable).show(
            table_lines(self.rows or [], now, self.config, self.show_idle, self.query)
        )
        self._show_detail(now)

    def _clock_text(self, now: datetime) -> Text:
        """The time, after "polling" while herdr's events are not coming in."""
        text = Text()
        if self.open_events is not None and self.rows is not None and not self.events_live:
            text.append("polling  ", style="dim")
        return text.append(now.astimezone().strftime("%H:%M:%S"))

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
        """Enter on an agent focuses its herdr pane (and in a popup then closes drover);
        on the fold line it unfolds."""
        key = event.row_key.value
        if key == FOLD_KEY:
            self.action_toggle_idle()
        elif key:
            self.run_worker(self._focus(key), group="focus", exit_on_error=False)

    async def _focus(self, pane_id: str) -> None:
        try:
            await asyncio.to_thread(self.focus_pane, pane_id)
        except HerdrError as exc:
            # Also in a popup: drover stays, so that the error can be read.
            self.notify(str(exc), title="Could not focus the pane", severity="error")
            return
        if self.popup:
            self.exit()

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
        """Esc clears the filter; in a popup with no filter to clear it closes drover."""
        box = self.query_one("#filter", Input)
        if self.popup and not box.has_class("shown"):
            self.exit()
            return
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


def run(popup: bool = False) -> int:
    # Log records go to Textual's devtools console; writing them to stderr would
    # garble the screen.
    logging.basicConfig(level=logging.WARNING, handlers=[TextualHandler()])
    prune_statusline_caches()
    app = DroverApp(popup=popup)
    app.run()
    return app.return_code or 0
