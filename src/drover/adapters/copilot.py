"""Copilot CLI adapter: reads `~/.copilot/session-state/<session_id>/`.

Format notes are in PLAN.md ("Data sources / Copilot CLI"). In short:

- `events.jsonl` holds the main agent's and its subagents' events. Subagent events have
  a top-level `agentId`; main-agent events have none. Everything below except the
  subagent list uses main-agent events only.
- Context used = input + cache_read + cache_write tokens of the last
  `session.usage_record` (its `inputTokens` when the split is missing). A
  `session.compaction_complete` replaces it with `postCompactionTokens` until the next
  call.
- Window: on the `long_context` tier, the model's window from `windows.toml` (what
  Copilot shows, e.g. 1M for claude-opus-5.5); otherwise, or for a model not in the
  table, the `maxPromptTokens` of the last call. Marked estimated.
- Exact context instead, when the private-copilot-repo statusline writes it (opt-in): a
  `~/.cache/drover/copilot/<session_id>.json` younger than 60 s wins over the estimate
  (`drover.statusline_cache`, shared with the Claude adapter).
- Model: the latest of `session.start`/`session.resume` `selectedModel`,
  `session.model_change` `newModel` and the usage record's `model` (the model that
  actually answered; it can be a fallback).
- cwd and branch from `session.start`/`session.resume` `context` and
  `session.context_changed`, else `workspace.yaml`; title is `workspace.yaml` `name`.
- Activity from `tool.execution_start`.
- Subagents from `subagent.started` / `completed` / `failed`, matched by `toolCallId`,
  named by the `description` of the `task` tool call that started them (else the
  agent's display name). A subagent that gets a new turn after it completed (a
  follow-up message) runs again until that turn ends (follow-ups often get no second
  `subagent.completed`). One without an end runs while it keeps writing events
  (`[subagents] stale_minutes`); after that, or after a `session.shutdown`, its state
  is unknown.

The first read of `events.jsonl` parses only its tail (see `drover.jsonl`), plus a cheap
scan of the skipped part that parses only the lines `_head_line` picks: subagent events,
session context and `task` calls. Tool calls and usage records older than the tail are
not seen.
"""

from __future__ import annotations

import json
import re
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from drover.adapters.base import Adapter
from drover.adapters.claude import describe_tool, parse_time
from drover.config import Config, load_config
from drover.jsonl import DEFAULT_FIRST_READ, JsonlTail, read_matching
from drover.model import ContextUsage, SessionDetails, Subagent, SubagentState
from drover.statusline_cache import default_cache_dir, read_statusline_cache
from drover.windows import default_windows, window_for

RECENT_TOOLS = 5
LONG_CONTEXT = "long_context"
CONTEXT_TOKEN_TYPES = ("input", "cache_read", "cache_write")
COPILOT_TOOL_KEYS = {
    "bash": "command",
    "view": "path",
    "edit": "path",
    "create": "path",
    "grep": "pattern",
    "rg": "pattern",
    "glob": "pattern",
    "task": "description",
    "web_fetch": "url",
    "skill": "skill",
    "report_intent": "intent",
    "sql": "description",
    "read_agent": "agent_id",
    "write_agent": "agent_id",
}

_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
# Events worth reading from the part of events.jsonl that the tail read skips. `type` is
# the first key of every event, so looking at the start of the line is enough.
_HEAD_TYPES = re.compile(
    rb'^\{"type":\s*"(subagent\.\w+|session\.(?:start|resume|context_changed|model_change'
    rb'|shutdown)|assistant\.turn_start|tool\.execution_start)"'
)
_TASK_TOOL = re.compile(rb'"toolName":\s*"task"')


def _head_line(line: bytes) -> bool:
    m = _HEAD_TYPES.match(line)
    if m is None:
        return False
    if m.group(1) == b"assistant.turn_start":
        return b'"agentId"' in line  # a subagent's new turn can reopen it
    if m.group(1) == b"tool.execution_start":
        return _TASK_TOOL.search(line) is not None  # names the subagent it starts
    return True


def default_session_state_dir() -> Path:
    return Path.home() / ".copilot" / "session-state"


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def usage_context(usage: Any) -> int | None:
    """Context used by one call: input + cache_read + cache_write tokens."""
    if not isinstance(usage, dict):
        return None
    details = (usage.get("copilotUsage") or {}).get("tokenDetails")
    if isinstance(details, list):
        counts = [
            _int(d.get("tokenCount"))
            for d in details
            if isinstance(d, dict) and d.get("tokenType") in CONTEXT_TOKEN_TYPES
        ]
        if any(c is not None for c in counts):
            return sum(c for c in counts if c is not None)
    return _int(usage.get("inputTokens"))


def read_workspace(path: Path) -> dict[str, str]:
    """The top-level scalars of `workspace.yaml` (a flat `key: value` file)."""
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        return {}
    out = {}
    for line in text.splitlines():
        if line[:1] in ("", " ", "\t", "#", "-") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        value = value.strip()
        if value[:1] == '"':
            try:
                value = json.loads(value)
            except ValueError:
                continue
        elif value[:1] == "'" and value.endswith("'") and len(value) > 1:
            value = value[1:-1].replace("''", "'")
        if isinstance(value, str):
            out[key.strip()] = value
    return out


@dataclass
class _Subagent:
    id: str
    name: str = ""
    agent_type: str = ""
    model: str | None = None
    started_at: datetime | None = None
    last_seen: datetime | None = None
    tokens: int | None = None  # context of its last call
    total_tokens: int | None = None  # from subagent.completed
    ended: SubagentState | None = None  # done / failed / unknown; None while open
    follow_up: bool = False  # running again after it ended (write_agent / read_agent)

    def state(
        self, now: datetime, stale_after: timedelta, file_time: datetime | None = None
    ) -> SubagentState:
        """`file_time` (the events file's mtime) stands in when no event had a timestamp."""
        if self.ended:
            return self.ended
        seen = self.last_seen or file_time
        if seen is not None and now - seen <= stale_after:
            return "running"
        return "unknown"

    def to_subagent(
        self, now: datetime, stale_after: timedelta, file_time: datetime | None = None
    ) -> Subagent:
        return Subagent(
            id=self.id,
            name=self.name or self.agent_type or self.id,
            agent_type=self.agent_type or "?",
            model=self.model,
            state=self.state(now, stale_after, file_time),
            tokens=self.tokens if self.tokens is not None else self.total_tokens,
            started_at=self.started_at,
        )


@dataclass
class _Session:
    directory: Path
    tail: JsonlTail
    workspace: dict[str, str] = field(default_factory=dict)
    workspace_mtime_ns: int | None = None
    cwd: str | None = None
    branch: str | None = None
    model: str | None = None
    tier: str | None = None
    used_tokens: int | None = None
    max_prompt_tokens: int | None = None
    tools: deque[str] = field(default_factory=lambda: deque(maxlen=RECENT_TOOLS))
    seen_tool_ids: deque[str] = field(default_factory=lambda: deque(maxlen=64))
    subagents: dict[str, _Subagent] = field(default_factory=dict)  # by agentId
    by_tool_call: dict[str, str] = field(default_factory=dict)  # toolCallId → agentId
    task_names: dict[str, str] = field(default_factory=dict)  # task toolCallId → description

    def reset(self) -> None:
        self.cwd = self.branch = self.model = self.tier = None
        self.used_tokens = self.max_prompt_tokens = None
        self.tools.clear()
        self.seen_tool_ids.clear()
        self.subagents.clear()
        self.by_tool_call.clear()
        self.task_names.clear()

    def refresh_workspace(self) -> None:
        path = self.directory / "workspace.yaml"
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            self.workspace, self.workspace_mtime_ns = {}, None
            return
        if mtime != self.workspace_mtime_ns:
            self.workspace, self.workspace_mtime_ns = read_workspace(path), mtime

    def apply(self, e: dict[str, Any]) -> None:
        kind, data = e.get("type"), e.get("data")
        if not isinstance(kind, str) or not isinstance(data, dict):
            return
        agent_id = _str(e.get("agentId"))
        if kind.startswith("subagent."):
            self._subagent_event(kind, data, agent_id, parse_time(e.get("timestamp")))
        elif agent_id is not None:
            self._subagent_activity(kind, data, agent_id, parse_time(e.get("timestamp")))
        else:
            self._main_event(kind, data)

    def _main_event(self, kind: str, data: dict[str, Any]) -> None:
        if kind in ("session.start", "session.resume"):
            self.model = _str(data.get("selectedModel")) or self.model
            self.tier = _str(data.get("contextTier")) or self.tier
            self._context(data.get("context"))
        elif kind == "session.context_changed":
            self._context(data)
        elif kind == "session.model_change":
            self.model = _str(data.get("newModel")) or self.model
            self.tier = _str(data.get("contextTier")) or self.tier
        elif kind == "session.usage_record":
            usage = data.get("usage")
            if not isinstance(usage, dict):
                return
            self.model = _str(usage.get("model")) or self.model
            if (tokens := usage_context(usage)) is not None:
                self.used_tokens = tokens
            self.max_prompt_tokens = _int(usage.get("maxPromptTokens")) or self.max_prompt_tokens
        elif kind == "session.compaction_complete":
            if data.get("success") is not False and (
                (post := _int(data.get("postCompactionTokens"))) is not None
            ):
                self.used_tokens = post
        elif kind == "tool.execution_start":
            call_id, name = data.get("toolCallId"), _str(data.get("toolName"))
            args = data.get("arguments")
            if (
                name == "task"
                and isinstance(call_id, str)
                and isinstance(args, dict)
                and (description := _str(args.get("description")))
            ):
                self.task_names[call_id] = description
            if name is None or (call_id is not None and call_id in self.seen_tool_ids):
                return
            self.seen_tool_ids.append(call_id)
            self.tools.append(
                describe_tool(name, data.get("arguments"), self.cwd_or_workspace, COPILOT_TOOL_KEYS)
            )
        elif kind == "session.shutdown":
            for sub in self.subagents.values():
                if sub.ended is None:
                    sub.ended = "unknown"

    def _context(self, ctx: Any) -> None:
        if isinstance(ctx, dict):
            self.cwd = _str(ctx.get("cwd")) or self.cwd
            self.branch = _str(ctx.get("branch")) or self.branch

    @property
    def cwd_or_workspace(self) -> str | None:
        return self.cwd or _str(self.workspace.get("cwd"))

    def _subagent_event(
        self, kind: str, data: dict[str, Any], agent_id: str | None, when: datetime | None
    ) -> None:
        call_id = _str(data.get("toolCallId"))
        key = agent_id or (call_id and self.by_tool_call.get(call_id)) or call_id
        if key is None:
            return
        if kind == "subagent.started":
            sub = self.subagents[key] = _Subagent(id=key, started_at=when)
            if call_id:
                self.by_tool_call[call_id] = key
            # The task call's description says what this subagent does; built-in agents
            # started without one have only their display name.
            sub.name = (
                (call_id and self.task_names.pop(call_id, None))
                or _str(data.get("agentDisplayName"))
                or ""
            )
            sub.agent_type = _str(data.get("agentType")) or _str(data.get("agentName")) or ""
            sub.model = _str(data.get("model"))
            sub.last_seen = when
            return
        sub = self.subagents.get(key)
        if sub is None:
            return  # started before the part of the file that was read
        sub.last_seen = when or sub.last_seen
        if kind == "subagent.completed":
            sub.ended = "done"
            sub.total_tokens = _int(data.get("totalTokens")) or sub.total_tokens
            sub.model = _str(data.get("model")) or sub.model
        elif kind == "subagent.failed":
            sub.ended = "failed"

    def _subagent_activity(
        self, kind: str, data: dict[str, Any], agent_id: str, when: datetime | None
    ) -> None:
        sub = self.subagents.get(agent_id)
        if sub is None:
            return
        sub.last_seen = when or sub.last_seen
        if kind == "assistant.turn_start" and sub.ended is not None:
            sub.ended, sub.follow_up = None, True  # a follow-up message started a turn
        elif kind == "assistant.turn_end" and sub.follow_up and sub.ended is None:
            # Follow-up turns often end without another subagent.completed. A subagent
            # with more to do starts its next turn within milliseconds of this one.
            sub.ended = "done"
        elif kind == "session.usage_record" and isinstance(data.get("usage"), dict):
            usage = data["usage"]
            if (tokens := usage_context(usage)) is not None:
                sub.tokens = tokens
            sub.model = _str(usage.get("model")) or sub.model


class CopilotAdapter(Adapter):
    kind = "copilot"

    def __init__(
        self,
        session_state_dir: Path | None = None,
        config: Config | None = None,
        first_read_bytes: int = DEFAULT_FIRST_READ,
        cache_dir: Path | None = None,
    ):
        self.session_state_dir = session_state_dir or default_session_state_dir()
        self.cache_dir = cache_dir or default_cache_dir(self.kind)
        self.first_read_bytes = first_read_bytes
        config = config or load_config()
        self.stale_after = timedelta(minutes=config.subagent_stale_minutes)
        self.windows = default_windows(self.kind) | config.windows
        self._sessions: dict[str, _Session] = {}

    def forget(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)

    def _read(self, session_id: str, now: datetime) -> SessionDetails | None:
        if not _SESSION_ID.match(session_id):
            return None
        directory = self.session_state_dir / session_id
        events = directory / "events.jsonl"
        if not events.exists():
            self._sessions.pop(session_id, None)
            return None
        s = self._sessions.get(session_id)
        if s is None:
            tail = JsonlTail(events, self.first_read_bytes)
            s = self._sessions[session_id] = _Session(directory=directory, tail=tail)

        s.refresh_workspace()
        entries = s.tail.read_new()
        if s.tail.restarted:
            s.reset()
            if s.tail.partial_start:
                # Subagents and session context from before the tail: a cheap scan that
                # parses only the lines `_head_line` picks.
                entries = read_matching(s.tail.path, s.tail.start, _head_line) + entries
        for e in entries:
            s.apply(e)

        mtime = s.tail.mtime_ns
        updated_at = datetime.fromtimestamp(mtime / 1e9, UTC) if mtime is not None else None
        subagents = [
            sub.to_subagent(now, self.stale_after, updated_at) for sub in s.subagents.values()
        ]
        subagents.sort(key=lambda a: (a.started_at or datetime.max.replace(tzinfo=UTC), a.id))
        return SessionDetails(
            session_id=session_id,
            title=_str(s.workspace.get("name")),
            cwd=s.cwd_or_workspace,
            branch=s.branch or _str(s.workspace.get("branch")),
            model=s.model,
            context=self._context(s, session_id, now),
            subagents=subagents,
            activity=s.tools[-1] if s.tools else None,
            recent_tools=list(s.tools),
            updated_at=updated_at,
        )

    def _context(self, s: _Session, session_id: str, now: datetime) -> ContextUsage | None:
        exact = read_statusline_cache(self.cache_dir / f"{session_id}.json", now)
        if exact is not None:
            return exact
        if s.used_tokens is None:
            return None
        table = window_for(s.model, self.windows)
        if s.tier == LONG_CONTEXT:
            window = table or s.max_prompt_tokens
        else:
            window = s.max_prompt_tokens or table
        return ContextUsage(used_tokens=s.used_tokens, window_tokens=window, exact=False)
