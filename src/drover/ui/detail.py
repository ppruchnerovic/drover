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
from drover.model import AgentRow, Subagent, WorkflowRun
from drover.ui.table import STATUS_STYLES, clip, context_style

MAX_SUBAGENTS = 6  # lines; the rest are counted in a "+ N more" line
NAME_WIDTH = 44
TYPE_WIDTH = 18

SUBAGENT_SYMBOLS = {"running": "●", "done": "✓", "failed": "✗", "unknown": "?"}
SUBAGENT_STYLES = {"running": "green", "done": "dim", "failed": "red", "unknown": "dim"}
_STATE_ORDER = {"running": 0, "failed": 1, "unknown": 2, "done": 3}


def subagent_order[T: Subagent | WorkflowRun](subagents: Iterable[T]) -> list[T]:
    """Running first, then failed, unknown and done; within a state the newest first.
    Workflow runs sort by their own state."""

    def key(s: Subagent | WorkflowRun) -> tuple:
        started = s.started_at.timestamp() if s.started_at else float("-inf")
        return (_STATE_ORDER.get(s.state, 2), -started)

    return sorted(subagents, key=key)


def subagent_lines(
    subagents: list[Subagent], now: datetime, workflows: Iterable[WorkflowRun] = ()
) -> list[Text]:
    """One line per plain subagent and per workflow run, in `subagent_order` (a run by
    its own state). Under a run, its agents that are not done, indented; its done agents
    are only counted on the run line. At most `MAX_SUBAGENTS` lines; a last line counts
    the agents whose line did not fit."""
    items = _subagent_items(subagents, workflows)
    shown, rest = items[:MAX_SUBAGENTS], items[MAX_SUBAGENTS:]
    plain = [x for kind, x, _ in shown if kind == "agent"]
    runs = [x for kind, x, _ in shown if kind == "run"]
    members = [x for kind, x, _ in shown if kind == "member"]
    type_width = min(
        TYPE_WIDTH,
        max([len(s.agent_type) for s in plain] + [len(RUN_TYPE)] * bool(runs), default=0),
    )
    name_width = min(
        NAME_WIDTH,
        max(
            [len(s.name) for s in plain]
            + [len(w.name) for w in runs]
            + [len(s.name) - type_width for s in members],
            default=0,
        ),
    )
    model_width = max((len(fmt.model(s.model)) for s in plain + members), default=0)
    lines = []
    for kind, x, agents in shown:
        if kind == "run":
            lines.append(_run_line(x, agents, type_width, name_width, now))
        elif kind == "member":
            lines.append(_agent_line(x, "     ", type_width + name_width, model_width, now))
        else:
            line = _agent_line(x, "   ", name_width, model_width, now, type_width)
            lines.append(line)
    hidden = Counter()
    hidden_runs = set()
    for kind, x, agents in rest:
        if kind == "run":
            hidden_runs.add(x.id)
            hidden.update(s.state for s in agents)
        elif kind == "agent" or x.workflow not in hidden_runs:
            hidden[x.state] += 1
    if rest:
        parts = ", ".join(f"{n} {state}" for state, n in hidden.items())
        lines.append(Text(f"   + {hidden.total()} more: {parts}", style="dim"))
    return lines


RUN_TYPE = "workflow"


def _subagent_items(
    subagents: list[Subagent], workflows: Iterable[WorkflowRun]
) -> list[tuple[str, object, list[Subagent]]]:
    """(kind, item, the run's agents) for every line: "agent" (a plain subagent), "run"
    and "member" (an agent of the run above it that is not done)."""
    runs = {w.id: w for w in workflows}
    by_run: dict[str, list[Subagent]] = {}
    plain = []
    for s in subagents:
        if s.workflow:
            by_run.setdefault(s.workflow, []).append(s)
        else:
            plain.append(s)
    for run_id, agents in by_run.items():
        if run_id not in runs:  # the adapter gave agents of a run it did not list
            running = any(a.state == "running" for a in agents)
            started = min((a.started_at for a in agents if a.started_at), default=None)
            runs[run_id] = WorkflowRun(run_id, run_id, "running" if running else "unknown", started)
    entries: list[Subagent | WorkflowRun] = plain + [runs[r] for r in by_run]
    items: list[tuple[str, object, list[Subagent]]] = []
    for x in subagent_order(entries):
        if isinstance(x, WorkflowRun):
            agents = by_run[x.id]
            items.append(("run", x, agents))
            members = [a for a in subagent_order(agents) if a.state != "done"]
            items += [("member", a, agents) for a in members]
        else:
            items.append(("agent", x, []))
    return items


def _agent_line(
    s: Subagent,
    indent: str,
    name_width: int,
    model_width: int,
    now: datetime,
    type_width: int | None = None,
) -> Text:
    """A subagent: symbol, type (not for agents of a run), name, model, tokens, and the
    time it has run or its state when that is not done."""
    style = SUBAGENT_STYLES.get(s.state, "dim")
    running = s.state == "running"
    line = Text.assemble(indent, (SUBAGENT_SYMBOLS.get(s.state, "?"), style), " ")
    if type_width is not None:
        line.append(clip(s.agent_type, type_width).ljust(type_width), "" if running else "dim")
        line.append("  ")
    line.append_text(
        Text.assemble(
            (clip(s.name, name_width).ljust(name_width), "" if running else "dim"),
            "  ",
            (fmt.model(s.model).ljust(model_width), "dim"),
            "  ",
            (f"{fmt.tokens(s.tokens):>4} tok", "dim"),
        )
    )
    _append_time_or_state(line, s.state, s.started_at, now)
    return line


def _run_line(
    w: WorkflowRun, agents: list[Subagent], type_width: int, name_width: int, now: datetime
) -> Text:
    """A workflow run: symbol, "workflow", its name, and its agents' states."""
    style = SUBAGENT_STYLES.get(w.state, "dim")
    counts = Counter(a.state for a in agents)
    running = counts.pop("running", 0)
    parts = [f"{running} running / {len(agents)}"]
    parts += [
        f"{counts[state]} {state}" for state in ("done", "failed", "unknown") if counts[state]
    ]
    line = Text.assemble(
        "   ",
        (SUBAGENT_SYMBOLS.get(w.state, "?"), style),
        " ",
        (clip(RUN_TYPE, type_width).ljust(type_width), "" if w.state == "running" else "dim"),
        "  ",
        (clip(w.name, name_width).ljust(name_width), "bold" if w.state == "running" else "dim"),
        "  ",
        (" · ".join(parts), "dim"),
    )
    _append_time_or_state(line, w.state, w.started_at, now)
    return line


def _append_time_or_state(
    line: Text, state: str, started_at: datetime | None, now: datetime
) -> None:
    if state == "running" and started_at:
        line.append(f"  {fmt.duration(now - started_at)}")
    elif state in ("failed", "unknown"):
        line.append(f"  {state}", style=SUBAGENT_STYLES.get(state, "dim"))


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
        lines += subagent_lines(row.subagents, now, row.workflows)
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
