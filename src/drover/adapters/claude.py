"""Claude Code adapter: reads `~/.claude/projects/<slug>/<session_id>.jsonl`.

Format notes are in PLAN.md ("Data sources / Claude Code"). In short:

- Only main-thread entries count (`isSidechain` false or missing).
- Model and context come from the last assistant entry with a real model (not
  `<synthetic>`): context used = input + cache_creation + cache_read tokens of its
  `usage`. A `compact_boundary` after it replaces that with `compactMetadata.postTokens`.
  The window size is not in the transcript; it comes from `windows.toml`, so the
  context is marked estimated.
- Exact context instead, when `drover statusline claude` writes it (opt-in): a
  `~/.cache/drover/claude/<session_id>.json` younger than 60 s wins over the estimate.
- Title from the latest `ai-title` entry; cwd and branch from the latest entry that has
  them.
- Subagents from `<session_id>/subagents/agent-<id>.meta.json` and `.jsonl`; their
  state from `finished` in the meta file, the `<task-notification>` the parent receives,
  and how recently the subagent's jsonl changed.
- Workflow runs from `<session_id>/subagents/workflows/wf_<id>/`: their agents from the
  run's `journal.jsonl` (`started`, `result`, `failed`), their final states from the run
  file `<session_id>/workflows/wf_<id>.json` that Claude Code writes when the run ends.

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
from drover.model import ContextUsage, SessionDetails, Subagent, SubagentState, WorkflowRun
from drover.statusline_cache import default_cache_dir, read_statusline_cache
from drover.windows import default_windows, window_for

SYNTHETIC_MODEL = "<synthetic>"
RECENT_TOOLS = 5
ACTIVITY_WIDTH = 80
# Notification statuses seen locally: completed, failed, killed, stopped.
FAILED_STATUSES = {"failed", "killed", "stopped"}
# Run file agent states seen locally: done, error.
FAILED_PROGRESS_STATES = {"error"} | FAILED_STATUSES
WORKFLOW_AGENT_TYPE = "workflow-subagent"  # the agentType of every workflow agent
# A workflow agent's transcript is read from its last 256 KB, enough for its last usage;
# a run can have hundreds of agents.
WORKFLOW_FIRST_READ = 256 * 1024

_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_NOTIFICATION = re.compile(
    r"<task-notification>.*?<task-id>([^<]+)</task-id>.*?<status>([^<]+)</status>", re.DOTALL
)


def default_projects_dir() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"
    return Path(base) / "projects"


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


def workflow_agent_state(
    progress_state: str | None,
    journal_end: str | None,
    run_status: str | None,
    jsonl_mtime: datetime | None,
    now: datetime,
    stale_after: timedelta,
) -> SubagentState:
    """The run file's state once the run has ended; else the journal's end line; an
    agent without either is running if it wrote recently and the run has not ended,
    otherwise unknown (failed if the run was killed or failed)."""
    if progress_state == "done":
        return "done"
    if progress_state in FAILED_PROGRESS_STATES:
        return "failed"
    if journal_end == "result":
        return "done"
    if journal_end == "failed":
        return "failed"
    if run_status is not None:
        return "failed" if run_status in FAILED_STATUSES else "unknown"
    if jsonl_mtime is not None and now - jsonl_mtime <= stale_after:
        return "running"
    return "unknown"


def _mtime(tail: JsonlTail) -> datetime | None:
    return datetime.fromtimestamp(tail.mtime_ns / 1e9, UTC) if tail.mtime_ns is not None else None


def _from_ms(value: Any) -> datetime | None:
    """Epoch milliseconds, as in the workflow run file."""
    return datetime.fromtimestamp(value / 1000, UTC) if isinstance(value, int) else None


def _str(d: dict[str, Any], key: str) -> str | None:
    value = d.get(key)
    return value if isinstance(value, str) and value else None


@dataclass
class _SubagentFiles:
    agent_id: str
    meta_path: Path | None  # None for workflow agents: the journal has what it says
    tail: JsonlTail
    meta: dict[str, Any] = field(default_factory=dict)
    meta_mtime_ns: int | None = None
    model: str | None = None
    tokens: int | None = None
    started_at: datetime | None = None

    def refresh(self) -> None:
        if self.meta_path is not None:
            self._refresh_meta(self.meta_path)
        self._refresh_transcript()

    def _refresh_meta(self, path: Path) -> None:
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            mtime = None
        if mtime is not None and mtime != self.meta_mtime_ns:
            try:
                meta = json.loads(path.read_text())
            except (OSError, ValueError):
                meta = None
            if isinstance(meta, dict):
                self.meta, self.meta_mtime_ns = meta, mtime

    def _refresh_transcript(self) -> None:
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
        jsonl_mtime = _mtime(self.tail)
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
class _WorkflowRun:
    """One run: `subagents/workflows/<run_id>/` (journal and agent transcripts) and the
    run file `workflows/<run_id>.json`, which appears when the run ends.

    Agents of a running run are read like plain subagents, but only until their journal
    end line is seen. Once the run file is there, its `workflowProgress` gives each
    agent's state, model, tokens and start, so the agent files are not read at all
    (only agents missing from it are read, once).
    """

    run_id: str
    directory: Path
    run_file: Path
    journal: JsonlTail
    started: dict[str, dict[str, Any]] = field(default_factory=dict)  # agent ID → line
    ends: dict[str, str] = field(default_factory=dict)  # agent ID → "result" | "failed"
    agents: dict[str, _SubagentFiles] = field(default_factory=dict)
    read_once: set[str] = field(default_factory=set)  # agents whose files are final
    run: dict[str, Any] | None = None  # the run file, once the run has ended
    run_mtime_ns: int | None = None
    progress: dict[str, dict[str, Any]] = field(default_factory=dict)  # agent ID → entry

    def refresh(self) -> None:
        self._refresh_run_file()
        entries = self.journal.read_new()
        if self.journal.restarted:
            self.started.clear()
            self.ends.clear()
        for e in entries:
            agent_id = e.get("agentId")
            if not isinstance(agent_id, str) or not agent_id:
                continue
            if e.get("type") == "started":
                self.started[agent_id] = e
            elif e.get("type") in ("result", "failed"):
                self.ends[agent_id] = e["type"]
        for agent_id in self.started:
            f = self.agents.get(agent_id)
            if f is None:
                path = self.directory / f"agent-{agent_id}.jsonl"
                f = self.agents[agent_id] = _SubagentFiles(
                    agent_id=agent_id,
                    meta_path=None,
                    tail=JsonlTail(path, first_read_bytes=WORKFLOW_FIRST_READ),
                )
            if agent_id in self.read_once:
                continue
            if self.run is not None and agent_id in self.progress:
                continue  # the run file has its numbers
            f.refresh()
            if agent_id in self.ends or self.run is not None:
                self.read_once.add(agent_id)  # it has ended: its transcript is complete

    def _refresh_run_file(self) -> None:
        try:
            mtime = self.run_file.stat().st_mtime_ns
        except OSError:
            return
        if mtime == self.run_mtime_ns:
            return
        try:
            run = json.loads(self.run_file.read_text())
        except (OSError, ValueError):
            return  # half written: try again on the next refresh
        if not isinstance(run, dict):
            return
        self.run, self.run_mtime_ns = run, mtime
        progress = run.get("workflowProgress")
        self.progress = {
            x["agentId"]: x
            for x in (progress if isinstance(progress, list) else [])
            if isinstance(x, dict) and isinstance(x.get("agentId"), str)
        }

    def status(self, launch: dict[str, Any] | None, notifications: dict[str, str]) -> str | None:
        """How the run ended: the run file's status, else the parent's task-notification
        for the run's task; None while it runs."""
        if self.run is not None:
            return _str(self.run, "status") or "completed"
        task_id = _str(launch or {}, "taskId")
        return notifications.get(task_id) if task_id else None

    def to_subagents(
        self, run_status: str | None, now: datetime, stale_after: timedelta
    ) -> list[Subagent]:
        out = []
        for agent_id, line in self.started.items():
            f = self.agents[agent_id]
            p = self.progress.get(agent_id, {})
            tokens = p.get("tokens") if f.tokens is None else f.tokens
            # The journal says "started" before the agent's transcript exists.
            written = _mtime(f.tail) or _mtime(self.journal)
            state = workflow_agent_state(
                _str(p, "state"), self.ends.get(agent_id), run_status, written, now, stale_after
            )
            out.append(
                Subagent(
                    id=agent_id,
                    name=_str(line, "label") or _str(p, "label") or agent_id,
                    agent_type=WORKFLOW_AGENT_TYPE,
                    model=f.model or _str(p, "model"),
                    state=state,
                    tokens=tokens if isinstance(tokens, int) else None,
                    started_at=f.started_at or _from_ms(p.get("startedAt")),
                    workflow=self.run_id,
                )
            )
        return out

    def to_workflow(
        self,
        run_status: str | None,
        launch: dict[str, Any] | None,
        agents: list[Subagent],
        now: datetime,
        stale_after: timedelta,
    ) -> WorkflowRun:
        if run_status is None:
            last = _mtime(self.journal)
            fresh = last is not None and now - last <= stale_after
            state = "running" if fresh or any(a.state == "running" for a in agents) else "unknown"
        elif run_status == "completed":
            state = "done"
        else:
            state = "failed" if run_status in FAILED_STATUSES else "unknown"
        started_at = _from_ms((self.run or {}).get("startTime")) or min(
            (a.started_at for a in agents if a.started_at), default=None
        )
        name = _str(self.run or {}, "workflowName") or _str(launch or {}, "workflowName")
        return WorkflowRun(
            id=self.run_id, name=name or self.run_id, state=state, started_at=started_at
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
    launches: dict[str, dict[str, Any]] = field(default_factory=dict)  # run ID → result
    workflows: dict[str, _WorkflowRun] = field(default_factory=dict)
    workflows_dir_mtime_ns: int | None = None

    def reset(self) -> None:
        self.title = self.cwd = self.branch = self.model = self.used_tokens = None
        self.tools.clear()
        self.seen_tool_ids.clear()
        self.notifications.clear()
        self.launches.clear()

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
        if kind == "user" and isinstance(e.get("toolUseResult"), dict):
            self._launch(e["toolUseResult"])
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

    def _launch(self, result: dict[str, Any]) -> None:
        """A Workflow tool result: `async_launched` with the run's `runId`, `taskId`
        (the task-notification at its end names this) and `workflowName`."""
        if result.get("status") == "async_launched" and _str(result, "runId"):
            self.launches[result["runId"]] = result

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
        self.cache_dir = cache_dir or default_cache_dir(self.kind)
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
        workflows = []
        for run_id, run in s.workflows.items():
            launch = s.launches.get(run_id)
            status = run.status(launch, s.notifications)
            agents = run.to_subagents(status, now, self.stale_after)
            workflows.append(run.to_workflow(status, launch, agents, now, self.stale_after))
            subagents += agents
        never = datetime.max.replace(tzinfo=UTC)
        subagents.sort(key=lambda a: (a.started_at or never, a.id))
        workflows.sort(key=lambda w: (w.started_at or never, w.id))
        mtime = s.tail.mtime_ns
        return SessionDetails(
            session_id=session_id,
            title=s.title,
            cwd=s.cwd,
            branch=s.branch,
            model=s.model,
            context=context,
            subagents=subagents,
            workflows=workflows,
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
        self._refresh_workflows(s, directory / "workflows")

    def _refresh_workflows(self, s: _Session, directory: Path) -> None:
        """Runs are listed again only when `subagents/workflows/` changes."""
        try:
            dir_mtime = directory.stat().st_mtime_ns
        except OSError:
            s.workflows.clear()
            s.workflows_dir_mtime_ns = None
            return
        if dir_mtime != s.workflows_dir_mtime_ns:
            s.workflows_dir_mtime_ns = dir_mtime
            found = {}
            session_dir = directory.parent.parent
            for run_dir in directory.glob("wf_*"):
                run_id = run_dir.name
                found[run_id] = s.workflows.get(run_id) or _WorkflowRun(
                    run_id=run_id,
                    directory=run_dir,
                    run_file=session_dir / "workflows" / f"{run_id}.json",
                    journal=JsonlTail(run_dir / "journal.jsonl"),
                )
            s.workflows = found
        for run in s.workflows.values():
            run.refresh()
