"""Claude Code adapter: reads `~/.claude/projects/<slug>/<session_id>.jsonl`.

Format notes are in PLAN.md ("Data sources / Claude Code"). In short:

- Only main-thread entries count (`isSidechain` false or missing).
- Model and context come from the last assistant entry with a real model (not
  `<synthetic>`): context used = input + cache_creation + cache_read tokens of its
  `usage`. A `compact_boundary` after it replaces that with `compactMetadata.postTokens`.
  The window size is not in the transcript; it comes from `windows.toml`, so the
  context is marked estimated.
- Exact context instead, when the private statusline writes it (opt-in): a
  `~/.cache/drover/claude/<session_id>.json` younger than 60 s wins over the estimate.
- Title from the latest `ai-title` entry; cwd and branch from the latest entry that has
  them.
- Subagents from `<session_id>/subagents/agent-<id>.meta.json` and `.jsonl`; their
  state from `finished` in the meta file, the `<task-notification>` the parent receives,
  and how recently the subagent's jsonl changed.

The first read of a transcript parses only its tail (see `drover.jsonl`), so a title,
tool call or task-notification older than that is not seen. The title then falls back
to herdr's terminal title, and a subagent that failed long ago shows as done.
"""

from __future__ import annotations

import json
import os
import re
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from drover.adapters.base import Adapter
from drover.config import Config, load_config
from drover.jsonl import JsonlTail, read_first
from drover.model import ContextUsage, SessionDetails, Subagent, SubagentState
from drover.windows import default_windows, window_for

SYNTHETIC_MODEL = "<synthetic>"
RECENT_TOOLS = 5
ACTIVITY_WIDTH = 80
CACHE_MAX_AGE = timedelta(seconds=60)
# Notification statuses seen locally: completed, failed, killed, stopped.
FAILED_STATUSES = {"failed", "killed", "stopped"}

_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_NOTIFICATION = re.compile(
    r"<task-notification>.*?<task-id>([^<]+)</task-id>.*?<status>([^<]+)</status>", re.DOTALL
)


def default_projects_dir() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"
    return Path(base) / "projects"


def default_cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "drover" / "claude"


def read_statusline_cache(
    path: Path, now: datetime, max_age: timedelta = CACHE_MAX_AGE
) -> ContextUsage | None:
    """Exact context from the statusline cache file, or None if it is missing, older
    than `max_age` or incomplete. The file holds `context_window_size`, `tokens` and
    `ts` (epoch seconds), among others; see private-claude-repo `statusline/README.md`."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    window, tokens, ts = data.get("context_window_size"), data.get("tokens"), data.get("ts")
    if not (_is_int(window) and _is_int(tokens) and _is_int(ts) and window > 0 and tokens >= 0):
        return None
    try:
        written = datetime.fromtimestamp(ts, UTC)
    except (OverflowError, OSError, ValueError):
        return None
    if now - written > max_age:
        return None
    return ContextUsage(used_tokens=tokens, window_tokens=window, exact=True)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def context_tokens(usage: Any) -> int | None:
    """input + cache_creation + cache_read: the same formula as `/context`."""
    if not isinstance(usage, dict):
        return None
    keys = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    values = [usage.get(k) for k in keys]
    if not any(isinstance(v, int) for v in values):
        return None
    return sum(v for v in values if isinstance(v, int))


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        t = datetime.fromisoformat(value)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


CLAUDE_TOOL_KEYS = {
    "Bash": "command",
    "Read": "file_path",
    "Edit": "file_path",
    "MultiEdit": "file_path",
    "Write": "file_path",
    "NotebookEdit": "notebook_path",
    "Glob": "pattern",
    "Grep": "pattern",
    "Agent": "description",
    "Task": "description",
    "WebFetch": "url",
    "WebSearch": "query",
    "Skill": "skill",
}
PATH_KEYS = ("file_path", "notebook_path", "path")


def describe_tool(
    name: str, args: Any, cwd: str | None = None, keys: Mapping[str, str] = CLAUDE_TOOL_KEYS
) -> str:
    """One-line summary of a tool call: "Bash: pytest -q", "Edit: src/app.py".

    `keys` maps a tool name to the argument worth showing; other tools show their first
    non-empty string argument. File paths under `cwd` are shown relative to it.
    """
    args = args if isinstance(args, dict) else {}
    key = keys.get(name)
    value = args.get(key) if key else None
    if not isinstance(value, str):
        value = next((v for v in args.values() if isinstance(v, str) and v.strip()), None)
    if not value:
        return name
    if key in PATH_KEYS and cwd and value.startswith(cwd.rstrip("/") + "/"):
        value = value[len(cwd.rstrip("/")) + 1 :]
    text = f"{name}: {' '.join(value.split())}"
    return text if len(text) <= ACTIVITY_WIDTH else text[: ACTIVITY_WIDTH - 1] + "…"


def subagent_state(
    meta: dict[str, Any],
    notification: str | None,
    jsonl_mtime: datetime | None,
    now: datetime,
    stale_after: timedelta,
) -> SubagentState:
    """failed if the parent was told so; done if finished; running if it wrote recently;
    otherwise unknown (killed, or its session ended)."""
    if notification in FAILED_STATUSES:
        return "failed"
    if meta.get("finished") is True or notification == "completed":
        return "done"
    if jsonl_mtime is not None and now - jsonl_mtime <= stale_after:
        return "running"
    return "unknown"


@dataclass
class _SubagentFiles:
    agent_id: str
    meta_path: Path
    tail: JsonlTail
    meta: dict[str, Any] = field(default_factory=dict)
    meta_mtime_ns: int | None = None
    model: str | None = None
    tokens: int | None = None
    started_at: datetime | None = None

    def refresh(self) -> None:
        try:
            mtime = self.meta_path.stat().st_mtime_ns
        except OSError:
            mtime = None
        if mtime is not None and mtime != self.meta_mtime_ns:
            try:
                meta = json.loads(self.meta_path.read_text())
            except (OSError, ValueError):
                meta = None
            if isinstance(meta, dict):
                self.meta, self.meta_mtime_ns = meta, mtime

        entries = self.tail.read_new()
        if self.tail.restarted:
            self.model = self.tokens = None
            first = read_first(self.tail.path) if self.tail.partial_start else None
            self.started_at = parse_time(
                (first or (entries[0] if entries else {})).get("timestamp")
            )
        for e in entries:
            if e.get("type") != "assistant" or not isinstance(e.get("message"), dict):
                continue
            msg = e["message"]
            if msg.get("model") == SYNTHETIC_MODEL:
                continue
            if isinstance(msg.get("model"), str):
                self.model = msg["model"]
            if (tokens := context_tokens(msg.get("usage"))) is not None:
                self.tokens = tokens

    def to_subagent(
        self, notification: str | None, now: datetime, stale_after: timedelta
    ) -> Subagent:
        meta = self.meta
        mtime = self.tail.mtime_ns
        jsonl_mtime = datetime.fromtimestamp(mtime / 1e9, UTC) if mtime is not None else None
        agent_type = meta.get("agentType") if isinstance(meta.get("agentType"), str) else ""
        name = meta.get("description") if isinstance(meta.get("description"), str) else ""
        model = meta.get("model") if isinstance(meta.get("model"), str) else self.model
        return Subagent(
            id=self.agent_id,
            name=name or agent_type or self.agent_id,
            agent_type=agent_type or "?",
            model=model,
            state=subagent_state(meta, notification, jsonl_mtime, now, stale_after),
            tokens=self.tokens,
            started_at=self.started_at,
        )


@dataclass
class _Session:
    path: Path
    tail: JsonlTail
    title: str | None = None
    cwd: str | None = None
    branch: str | None = None
    model: str | None = None
    used_tokens: int | None = None
    tools: deque[str] = field(default_factory=lambda: deque(maxlen=RECENT_TOOLS))
    seen_tool_ids: deque[str] = field(default_factory=lambda: deque(maxlen=64))
    notifications: dict[str, str] = field(default_factory=dict)  # agent ID → status
    subagents: dict[str, _SubagentFiles] = field(default_factory=dict)
    subagents_dir_mtime_ns: int | None = None

    def reset(self) -> None:
        self.title = self.cwd = self.branch = self.model = self.used_tokens = None
        self.tools.clear()
        self.seen_tool_ids.clear()
        self.notifications.clear()

    def apply(self, e: dict[str, Any]) -> None:
        kind = e.get("type")
        if kind == "ai-title":
            if isinstance(e.get("aiTitle"), str) and e["aiTitle"].strip():
                self.title = e["aiTitle"]
            return
        if kind == "queue-operation":
            self._notification(e.get("content"))
            return
        if kind not in ("assistant", "user", "system") or e.get("isSidechain"):
            return
        if isinstance(e.get("cwd"), str):
            self.cwd = e["cwd"]
        if isinstance(e.get("gitBranch"), str) and e["gitBranch"]:
            self.branch = e["gitBranch"]
        msg = e.get("message")
        if kind == "user" and isinstance(msg, dict):
            self._notification(msg.get("content"))
        elif kind == "assistant" and isinstance(msg, dict):
            self._assistant(msg)
        elif kind == "system" and e.get("subtype") == "compact_boundary":
            post = (e.get("compactMetadata") or {}).get("postTokens")
            if isinstance(post, int):
                self.used_tokens = post

    def _assistant(self, msg: dict[str, Any]) -> None:
        if msg.get("model") == SYNTHETIC_MODEL:
            return
        if isinstance(msg.get("model"), str):
            self.model = msg["model"]
        if (tokens := context_tokens(msg.get("usage"))) is not None:
            self.used_tokens = tokens
        for block in msg.get("content") or []:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            if block.get("id") in self.seen_tool_ids or not isinstance(block.get("name"), str):
                continue
            self.seen_tool_ids.append(block.get("id"))
            self.tools.append(describe_tool(block["name"], block.get("input"), self.cwd))

    def _notification(self, content: Any) -> None:
        if isinstance(content, str) and "<task-notification>" in content:
            for agent_id, status in _NOTIFICATION.findall(content):
                self.notifications[agent_id.strip()] = status.strip()


class ClaudeAdapter(Adapter):
    kind = "claude"

    def __init__(
        self,
        projects_dir: Path | None = None,
        config: Config | None = None,
        cache_dir: Path | None = None,
    ):
        self.projects_dir = projects_dir or default_projects_dir()
        self.cache_dir = cache_dir or default_cache_dir()
        config = config or load_config()
        self.stale_after = timedelta(minutes=config.subagent_stale_minutes)
        self.windows = default_windows(self.kind) | config.windows
        self._sessions: dict[str, _Session] = {}

    def find_transcript(self, session_id: str) -> Path | None:
        """`<projects>/*/<session_id>.jsonl`; the newest one if several match."""
        if not _SESSION_ID.match(session_id):
            return None
        matches = list(self.projects_dir.glob(f"*/{session_id}.jsonl"))
        if not matches:
            return None
        return max(matches, key=lambda p: p.stat().st_mtime_ns)

    def forget(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)

    def _read(self, session_id: str, now: datetime) -> SessionDetails | None:
        s = self._sessions.get(session_id)
        if s is None or not s.path.exists():
            path = self.find_transcript(session_id)
            if path is None:
                self._sessions.pop(session_id, None)
                return None
            s = self._sessions[session_id] = _Session(path=path, tail=JsonlTail(path))

        entries = s.tail.read_new()
        if s.tail.restarted:
            s.reset()
        for e in entries:
            s.apply(e)
        self._refresh_subagents(s, session_id)

        context = read_statusline_cache(self.cache_dir / f"{session_id}.json", now)
        if context is None and s.used_tokens is not None:
            window = window_for(s.model, self.windows)
            context = ContextUsage(used_tokens=s.used_tokens, window_tokens=window, exact=False)
        subagents = [
            f.to_subagent(s.notifications.get(agent_id), now, self.stale_after)
            for agent_id, f in s.subagents.items()
        ]
        subagents.sort(key=lambda a: (a.started_at or datetime.max.replace(tzinfo=UTC), a.id))
        mtime = s.tail.mtime_ns
        return SessionDetails(
            session_id=session_id,
            title=s.title,
            cwd=s.cwd,
            branch=s.branch,
            model=s.model,
            context=context,
            subagents=subagents,
            activity=s.tools[-1] if s.tools else None,
            recent_tools=list(s.tools),
            updated_at=datetime.fromtimestamp(mtime / 1e9, UTC) if mtime is not None else None,
        )

    def _refresh_subagents(self, s: _Session, session_id: str) -> None:
        directory = s.path.parent / session_id / "subagents"
        try:
            dir_mtime = directory.stat().st_mtime_ns
        except OSError:
            s.subagents.clear()
            s.subagents_dir_mtime_ns = None
            return
        if dir_mtime != s.subagents_dir_mtime_ns:
            s.subagents_dir_mtime_ns = dir_mtime
            found = {}
            for meta_path in directory.glob("agent-*.meta.json"):
                agent_id = meta_path.name.removeprefix("agent-").removesuffix(".meta.json")
                found[agent_id] = s.subagents.get(agent_id) or _SubagentFiles(
                    agent_id=agent_id,
                    meta_path=meta_path,
                    tail=JsonlTail(directory / f"agent-{agent_id}.jsonl"),
                )
            s.subagents = found
        for f in s.subagents.values():
            f.refresh()
