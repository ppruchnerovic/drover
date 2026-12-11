"""The agent table: one line per agent, idle agents folded into one line.

The cell functions are plain functions of an `AgentRow`, so they can be tested without
an app. `AgentTable.show()` changes only the cells that differ, and rebuilds the table
only when the set or order of lines or the layout changes; the cursor then stays on the
same agent.

A line has a cell for every column of every layout (`CELLS`); the table shows those of
the first layout in `LAYOUTS` that fits the pane, so a narrow pane drops the model and
shortens the context bar instead of cutting off the activity.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from rich.text import Text
from textual.binding import Binding
from textual.widgets import DataTable

from drover import fmt
from drover.config import Config
from drover.model import AgentRow, ContextUsage

# The cells of a line, in this order; a layout shows some of them.
CELLS = (
    "st",
    "agent",
    "project",
    "model",
    "context",  # bar of BAR_WIDTH and %
    "sub",
    "for",
    "activity",
    "context-short",  # bar of SHORT_BAR_WIDTH and %
    "percent",  # % only
)
FOLD_KEY = "idle-fold"  # row key of the "N idle agents" line; pane IDs are the others
BAR_WIDTH = 10
SHORT_BAR_WIDTH = 5
PROJECT_WIDTH = 40
# The narrowest the two flexible columns get; the activity's is its header. In the wide
# layout the project column cannot be narrower than its header either; the narrow ones
# have a shorter header and keep the fold line's "(i to show)" whole.
MIN_PROJECT_WIDTH = 16
MIN_NARROW_PROJECT_WIDTH = len("(i to show)")
MIN_ACTIVITY_WIDTH = 8


@dataclass(frozen=True)
class Layout:
    columns: tuple[tuple[str, str], ...]  # (cell key, header); the cell key is the column key
    min_project: int


def _layout(project: str, context: tuple[tuple[str, str], ...], min_project: int) -> Layout:
    """The columns, with the project header and the model and context columns given."""
    columns = (
        ("st", "ST"),
        ("agent", "AGENT"),
        ("project", project),
        *context,
        ("sub", "SUB"),
        ("for", "FOR"),
        ("activity", "ACTIVITY"),
    )
    return Layout(columns, min_project)


# From about 85 columns: everything, as wide as it gets. Narrower (down to about 65
# columns): no model (the detail panel has it) and a short context bar. Narrower still,
# to about 60: the context % only. A pane too narrow for that cuts off the right edge of
# the activity. The thresholds depend on the values (PLAN.md, UI).
WIDE = _layout("PROJECT / BRANCH", (("model", "MODEL"), ("context", "CONTEXT")), MIN_PROJECT_WIDTH)
LAYOUTS = (
    WIDE,
    _layout("PROJECT", (("context-short", "CONTEXT"),), MIN_NARROW_PROJECT_WIDTH),
    _layout("PROJECT", (("percent", "CTX"),), MIN_NARROW_PROJECT_WIDTH),
)

STATUS_STYLES = {
    "blocked": "bold red",
    "working": "green",
    "done": "cyan",
    "idle": "dim",
    "unknown": "dim",
}

Cells = tuple[Text, ...]


def context_style(percent: float, config: Config) -> str:
    """green below `[context] yellow_percent`, yellow below `red_percent`, red from there."""
    if percent >= config.context_red_percent:
        return "red"
    if percent >= config.context_yellow_percent:
        return "yellow"
    return "green"


def context_cell(c: ContextUsage | None, config: Config, bar: int = BAR_WIDTH) -> Text:
    """ "████████░░   81%"; "~" before an estimated %; tokens only for an unknown window.
    `bar` is the bar's width; with 0 the cell is the % alone ("81%", or "38k")."""
    if c is None:
        return Text(fmt.NONE, style="dim")
    percent = c.percent
    if percent is None:
        return Text(f"{fmt.tokens(c.used_tokens)}{' tok' if bar else ''}")
    style = context_style(percent, config)
    label = f"{'' if c.exact else '~'}{percent:.0f}%"
    if not bar:
        return Text(label, style=style, justify="right")
    filled = min(bar, max(0, int(percent / 100 * bar + 0.5)))
    return Text.assemble(
        ("█" * filled, style),
        ("░" * (bar - filled), "dim"),
        (label.rjust(6 if bar >= BAR_WIDTH else 5), style),
    )


def status_cell(status: str) -> Text:
    return Text(fmt.status_symbol(status), style=STATUS_STYLES.get(status, "dim"))


def clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def row_cells(row: AgentRow, now: datetime, config: Config) -> Cells:
    dim = "dim" if row.status == "idle" else ""
    return (
        status_cell(row.status),
        Text(row.kind, style=dim),
        Text(clip(fmt.project(row), PROJECT_WIDTH), style=dim),
        Text(fmt.model(row.model) if row.model else fmt.NONE, style=dim),
        context_cell(row.context, config),
        Text(fmt.subagents(row), style="bold" if row.running_subagents else dim),
        Text(fmt.status_for(row, now), style=dim),
        Text(row.activity or fmt.NONE, style=dim),
        context_cell(row.context, config, SHORT_BAR_WIDTH),
        context_cell(row.context, config, 0),
    )


def fold_cells(count: int, shown: bool) -> Cells:
    """The line that stands for the idle agents. It reads across the first columns,
    "·  42 idle  (i to show)", and is short enough for the narrowest project column."""
    return (
        status_cell("idle"),
        Text(f"{count} idle", style="dim"),
        Text(f"(i to {'hide' if shown else 'show'})", style="dim"),
        *(Text("") for _ in CELLS[3:]),
    )


def matches(row: AgentRow, query: str) -> bool:
    """Every word of the query is in one of the row's texts (case-insensitive)."""
    hay = " ".join(
        filter(
            None,
            (
                row.kind,
                row.status,
                row.cwd,
                row.branch,
                row.title,
                fmt.model(row.model) if row.model else None,  # as shown: no "claude-"
                row.workspace,
                row.tab,
                row.pane_id,
                row.activity,
            ),
        )
    ).lower()
    return all(word in hay for word in query.lower().split())


def table_lines(
    rows: Iterable[AgentRow], now: datetime, config: Config, show_idle: bool, query: str = ""
) -> list[tuple[str, Cells]]:
    """(row key, cells) for each table line. `rows` are sorted, idle agents last; the
    fold line stands in their place, or above them when they are shown."""
    rows = [r for r in rows if matches(r, query)]
    idle = [r for r in rows if r.status == "idle"]
    lines = [(r.pane_id, row_cells(r, now, config)) for r in rows if r.status != "idle"]
    if idle:
        lines.append((FOLD_KEY, fold_cells(len(idle), show_idle)))
        if show_idle:
            lines += [(r.pane_id, row_cells(r, now, config)) for r in idle]
    return lines


def layout_cells(lines: list[tuple[str, Cells]], layout: Layout) -> list[tuple[str, Cells]]:
    """Each line with the layout's cells only, in the order of its columns."""
    indexes = [CELLS.index(key) for key, _ in layout.columns]
    return [(key, tuple(cells[i] for i in indexes)) for key, cells in lines]


def _widths(lines: list[tuple[str, Cells]], layout: Layout, width: int, padding: int):
    """For lines with the layout's cells: the natural width of each column (its widest
    cell or its header), the indexes of the project and activity columns, and the room
    the other columns leave for those two."""
    natural = [
        max(len(label), *(cells[i].cell_len for _, cells in lines))
        for i, (_, label) in enumerate(layout.columns)
    ]
    keys = [key for key, _ in layout.columns]
    project, activity = keys.index("project"), keys.index("activity")
    room = width - sum(
        n + 2 * padding for i, n in enumerate(natural) if i not in (project, activity)
    )
    return natural, project, activity, room - 4 * padding


def pick_layout(lines: list[tuple[str, Cells]], width: int, padding: int = 1) -> Layout:
    """The first of `LAYOUTS` in which the project and activity columns get at least
    their minimum width, or the last one."""
    if width <= 0 or not lines:
        return WIDE
    for layout in LAYOUTS:
        natural, project, _, room = _widths(layout_cells(lines, layout), layout, width, padding)
        if room >= min(natural[project], layout.min_project) + MIN_ACTIVITY_WIDTH:
            return layout
    return LAYOUTS[-1]


def fit(
    lines: list[tuple[str, Cells]], width: int, padding: int = 1, layout: Layout = WIDE
) -> list[tuple[str, Cells]]:
    """The layout's cells of each line, with the project and activity cells clipped so
    that the lines fit `width` cells. The other columns keep their full text. Neither
    gets narrower than its minimum, so a pane too narrow for the layout cuts off the
    activity."""
    lines = layout_cells(lines, layout)
    if width <= 0 or not lines:
        return lines
    natural, project, activity, room = _widths(lines, layout, width, padding)
    # When both are too long they share the room half and half.
    reserve = min(natural[activity], max(MIN_ACTIVITY_WIDTH, room // 2))
    project_width = min(natural[project], max(layout.min_project, room - reserve))
    activity_width = max(MIN_ACTIVITY_WIDTH, room - project_width)
    fitted = []
    for key, cells in lines:
        cells = list(cells)
        for i, limit in ((project, project_width), (activity, activity_width)):
            if cells[i].cell_len > limit:
                cells[i] = cells[i].copy()
                cells[i].truncate(limit, overflow="ellipsis")
        fitted.append((key, tuple(cells)))
    return fitted


class AgentTable(DataTable):
    BINDINGS = [  # noqa: RUF012
        Binding("enter", "select_cursor", "Focus pane"),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
    ]

    def __init__(self, **kwargs) -> None:
        super().__init__(cursor_type="row", zebra_stripes=False, **kwargs)
        self._lines: list[tuple[str, Cells]] = []  # as given to show()
        self._shown: dict[str, Cells] = {}  # as drawn: the layout's cells, fitted
        self.layout_shown: Layout = WIDE

    @property
    def keys(self) -> list[str]:
        return list(self._shown)

    @property
    def selected_key(self) -> str | None:
        """The row key under the cursor: a pane ID, `FOLD_KEY`, or None when empty."""
        keys = self.keys
        return keys[self.cursor_row] if 0 <= self.cursor_row < len(keys) else None

    def show(self, lines: list[tuple[str, Cells]]) -> None:
        self._lines = lines
        # Not `size`: that includes the scrollbar.
        width = self.scrollable_content_region.width
        layout = pick_layout(lines, width, self.cell_padding)
        fitted = fit(lines, width, self.cell_padding, layout)
        keys = [key for key, _ in fitted]
        if keys == self.keys and self.columns and layout == self.layout_shown:
            for key, cells in fitted:
                for (column, _), new, old in zip(
                    layout.columns, cells, self._shown[key], strict=True
                ):
                    if new != old:
                        self.update_cell(key, column, new, update_width=True)
        else:
            selected, index = self.selected_key, self.cursor_row
            # With the columns, because a column never gets narrower when rows are added.
            self.clear(columns=True)
            for column, label in layout.columns:
                self.add_column(label, key=column)
            for key, cells in fitted:
                self.add_row(*cells, key=key)
            if keys:
                row = keys.index(selected) if selected in keys else min(index, len(keys) - 1)
                self.move_cursor(row=max(0, row))
        self._shown = dict(fitted)
        self.layout_shown = layout

    def on_resize(self) -> None:
        self.show(self._lines)

    def plain_lines(self) -> list[str]:
        """The table as text, for tests and debugging."""
        return ["  ".join(cell.plain for cell in cells).rstrip() for cells in self._shown.values()]
