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
    subagents: list[Subagent] = field(default_factory=list)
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
    kind: str  # "claude" | "copilot" | ...
    herdr_name: str | None
    pane_id: str
    workspace: str
    status: str  # herdr: working|blocked|done|idle|unknown
    status_since: datetime | None
    cwd: str
    branch: str | None
    title: str  # terminal_title_stripped or session name
    model: str | None
    context: ContextUsage | None
    subagents: list[Subagent]
    activity: str | None  # e.g. "Bash: pytest -q", "Edit src/app.py"
    recent_tools: list[str]
    session_id: str | None
