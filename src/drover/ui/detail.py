"""The detail panel for the selected agent: where it runs, its subagents and its last
tool calls."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from pathlib import PurePath

from rich.text import Text
from textual.widgets import Static

from drover import fmt
from drover.config import Config
from drover.model import AgentRow, Subagent
from drover.ui.table import STATUS_STYLES, clip, context_style

MAX_SUBAGENTS = 6  # lines; the rest are counted in a "+ N more" line
NAME_WIDTH = 44
TYPE_WIDTH = 18

SUBAGENT_SYMBOLS = {"running": "●", "done": "✓", "failed": "✗", "unknown": "?"}
SUBAGENT_STYLES = {"running": "green", "done": "dim", "failed": "red", "unknown": "dim"}
_STATE_ORDER = {"running": 0, "failed": 1, "unknown": 2, "done": 3}


def subagent_order(subagents: Iterable[Subagent]) -> list[Subagent]:
    """Running first, then failed, unknown and done; within a state the newest first."""

    def key(s: Subagent) -> tuple:
        started = s.started_at.timestamp() if s.started_at else float("-inf")
        return (_STATE_ORDER.get(s.state, 2), -started)

    return sorted(subagents, key=key)


def subagent_lines(subagents: list[Subagent], now: datetime) -> list[Text]:
    ordered = subagent_order(subagents)
    shown, rest = ordered[:MAX_SUBAGENTS], ordered[MAX_SUBAGENTS:]
    type_width = min(TYPE_WIDTH, max((len(s.agent_type) for s in shown), default=0))
    name_width = min(NAME_WIDTH, max((len(s.name) for s in shown), default=0))
    model_width = max((len(fmt.model(s.model)) for s in shown), default=0)
    lines = []
    for s in shown:
        style = SUBAGENT_STYLES.get(s.state, "dim")
        running = s.state == "running"
        line = Text.assemble(
            "   ",
            (SUBAGENT_SYMBOLS.get(s.state, "?"), style),
            " ",
            (clip(s.agent_type, type_width).ljust(type_width), "" if running else "dim"),
            "  ",
            (clip(s.name, name_width).ljust(name_width), "" if running else "dim"),
            "  ",
            (fmt.model(s.model).ljust(model_width), "dim"),
            "  ",
            (f"{fmt.tokens(s.tokens):>4} tok", "dim"),
        )
        if running and s.started_at:
            line.append(f"  {fmt.duration(now - s.started_at)}")
        elif s.state in ("failed", "unknown"):
            line.append(f"  {s.state}", style=style)
        lines.append(line)
    if rest:
        counts = Counter(s.state for s in rest)
        parts = ", ".join(f"{n} {state}" for state, n in counts.items())
        lines.append(Text(f"   + {len(rest)} more: {parts}", style="dim"))
    return lines


def agent_detail(row: AgentRow, now: datetime, config: Config) -> Text:
    project = PurePath(row.cwd).name if row.cwd else "?"
    head = Text(" ")
    head.append(project, style="bold")
    if row.branch:
        head.append(f"  {row.branch}")
    if row.title:
        head.append(f' · "{row.title}"')
    place = " / ".join(p for p in (row.workspace, row.tab) if p)
    if place:
        head.append(f" · {place}", style="dim")
    head.append(f" · pane {row.pane_id}", style="dim")

    state = Text(" ")
    state.append(
        f"{fmt.status_symbol(row.status)} {row.status} {fmt.status_for(row, now)}",
        style=STATUS_STYLES.get(row.status, "dim"),
    )
    state.append(f" · {row.kind}")
    if row.model:
        state.append(f" {fmt.model(row.model)}")
    if row.context:
        percent = row.context.percent
        state.append(" · context ")
        state.append(
            fmt.context(row.context),
            style=context_style(percent, config) if percent is not None else "",
        )
        if percent is not None and not row.context.exact:
            state.append(" (estimated)", style="dim")
    if row.updated_at:
        state.append(f" · last write {fmt.duration(now - row.updated_at)} ago", style="dim")

    lines = [head, state]
    if row.subagents:
        lines.append(Text(f" Subagents  {row.running_subagents} running / {len(row.subagents)}"))
        lines += subagent_lines(row.subagents, now)
    if row.recent_tools:
        # Newest first, so a narrow panel cuts off the oldest.
        tools = Text(" Recent tools: ", style="dim")
        tools.append(" | ".join(reversed(row.recent_tools)), style="")
        lines.append(tools)
    return Text("\n").join(lines)


def idle_detail(rows: Iterable[AgentRow], shown: bool) -> Text:
    """For the fold line: how many idle agents of each kind."""
    kinds = Counter(r.kind for r in rows if r.status == "idle")
    parts = ", ".join(f"{n} {kind}" for kind, n in sorted(kinds.items()))
    hint = "hide" if shown else "show"
    return Text.assemble(
        " ",
        (f"{sum(kinds.values())} idle agents", "bold"),
        f": {parts}" if parts else "",
        (f" · i or enter to {hint} them", "dim"),
    )


class DetailPanel(Static):
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.text: Text | None = None  # what the panel shows

    def show(self, text: Text | None) -> None:
        text = text if text is not None else Text(" No agent selected", style="dim")
        # The panel is drawn every second for the running times; skip unchanged text.
        if text != self.text:
            self.text = text
            self.update(text)
