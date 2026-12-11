"""Data model shared by the adapters, the collector and the UI (see PLAN.md)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Literal

SubagentState = Literal["running", "done", "failed", "unknown"]


@dataclass
class ContextUsage:
    used_tokens: int
    window_tokens: int | None  # None = unknown model; show tokens without %
    exact: bool  # False = estimated from usage + window table

    @property
    def percent(self) -> float | None:
        if not self.window_tokens:
            return None
        return 100.0 * self.used_tokens / self.window_tokens


@dataclass
class Subagent:
    id: str
    name: str  # display name / description
    agent_type: str
    model: str | None
    state: SubagentState
    tokens: int | None
    started_at: datetime | None
    workflow: str | None = None  # the ID of the workflow run that started it, if any


@dataclass
class WorkflowRun:
    """A workflow run of a session; its agents are the subagents whose `workflow` is
    this `id`."""

    id: str
    name: str  # the workflow's name, else the run ID
    state: SubagentState  # running until the run ends; done, failed or unknown after
    started_at: datetime | None


@dataclass
class SessionDetails:
    """What an adapter knows about one agent session, read from its session files.

    The collector merges this with herdr's data into an `AgentRow`. Every field except
    `session_id` may be empty: adapters fill in what they find and skip the rest.
    """

    session_id: str
    title: str | None = None  # session title (Claude ai-title, Copilot name)
    cwd: str | None = None
    branch: str | None = None
    model: str | None = None
    context: ContextUsage | None = None
    subagents: list[Subagent] = field(default_factory=list)  # with workflow agents
    workflows: list[WorkflowRun] = field(default_factory=list)
    activity: str | None = None  # last tool call, e.g. "Bash: pytest -q"
    recent_tools: list[str] = field(default_factory=list)  # oldest first, activity last
    updated_at: datetime | None = None  # mtime of the main session file

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        if self.context is not None:
            d["context"]["percent"] = self.context.percent
        return d


@dataclass
class AgentRow:
    """One live herdr agent: herdr's data merged with its adapter's `SessionDetails`."""

    kind: str  # "claude" | "copilot" | ...
    pane_id: str
    workspace: str  # herdr workspace label
    tab: str  # herdr tab label
    status: str  # herdr: working|blocked|done|idle|unknown
    status_since: datetime | None
    # True when the status was already set when drover started: status_since is then
    # drover's start time and the real time is earlier (shown as "≥ 4m").
    status_since_at_least: bool
    cwd: str
    branch: str | None
    title: str  # session title (Claude ai-title, Copilot name), else the terminal title
    model: str | None
    context: ContextUsage | None
    subagents: list[Subagent]
    activity: str | None  # e.g. "Bash: pytest -q", "Edit src/app.py"
    recent_tools: list[str]
    session_id: str | None
    updated_at: datetime | None = None  # last write to the session file
    focused: bool = False  # herdr's focused pane
    workflows: list[WorkflowRun] = field(default_factory=list)

    @property
    def running_subagents(self) -> int:
        return sum(1 for s in self.subagents if s.state == "running")

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready: datetimes as ISO 8601 strings, context with its percent."""
        d = _iso(asdict(self))
        if self.context is not None:
            d["context"]["percent"] = self.context.percent
        d["running_subagents"] = self.running_subagents
        return d


def _iso(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _iso(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_iso(v) for v in value]
    return value
