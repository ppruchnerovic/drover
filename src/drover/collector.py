"""Merge herdr's live agents with what the adapters read from their session files.

`Collector.refresh()` takes a herdr snapshot and returns one `AgentRow` per live agent,
sorted for display (see `sort_key`). The collector is kept for the life of the app:

- **Incremental reads.** Each adapter is called with the agent's session ID and re-reads
  only files whose size or mtime changed since its last call (`drover.jsonl.JsonlTail`
  and the adapters' own mtime checks), so a refresh with nothing new costs a few `stat`s
  per agent.
- **Idle agents** are read again only every `[refresh] idle_seconds` (30 s); in between
  their last details are reused. An agent whose status changes is read at once.
- **Status time.** herdr gives sequence numbers, not timestamps, so the collector records
  when it sees a status change: a different status, or a new `state_change_seq` (a
  global counter herdr bumps on every status change, which also catches a change and
  back between two refreshes). A status seen for the first time, including every status
  at startup, only has a lower bound: `status_since` is when drover first saw it and
  `status_since_at_least` is True (shown as "≥ 4m").
- **Failures stay local.** An adapter that raises or returns None gives a row with
  herdr's data only; the other rows are unaffected. Kinds without an adapter (codex, …)
  get herdr-only rows too.
- Sessions and panes that are gone are forgotten, so adapters drop their read state.
- An untested herdr protocol sets `warning` (shown by the UI and `drover snapshot`)
  instead of failing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from drover import herdr
from drover.adapters.base import Adapter
from drover.config import Config, load_config
from drover.herdr import HerdrAgent, HerdrSnapshot
from drover.model import AgentRow, SessionDetails

log = logging.getLogger(__name__)

# Display order of herdr statuses: agents that need attention first. Others sort with
# "unknown".
STATUS_ORDER = {"blocked": 0, "working": 1, "done": 2, "unknown": 3, "idle": 4}
_LATEST = datetime.max.replace(tzinfo=UTC)


def default_adapters(config: Config | None = None) -> list[Adapter]:
    from drover.adapters.claude import ClaudeAdapter
    from drover.adapters.copilot import CopilotAdapter

    return [ClaudeAdapter(config=config), CopilotAdapter(config=config)]


@dataclass
class _Status:
    status: str
    seq: int | None
    since: datetime
    at_least: bool


@dataclass
class _Read:
    details: SessionDetails | None
    read_at: datetime
    status: str  # the agent's status when it was read


class Collector:
    def __init__(
        self,
        adapters: Iterable[Adapter] | None = None,
        source: Callable[[], HerdrSnapshot] = herdr.snapshot,
        config: Config | None = None,
    ):
        config = config or load_config()
        if adapters is None:
            adapters = default_adapters(config)
        self.adapters: dict[str, Adapter] = {a.kind: a for a in adapters}
        self.source = source
        self.idle_refresh = timedelta(seconds=config.idle_refresh_seconds)
        self.started_at: datetime | None = None  # time of the first refresh
        self.herdr: HerdrSnapshot | None = None  # the last snapshot
        self._statuses: dict[str, _Status] = {}  # by pane ID
        self._reads: dict[tuple[str, str], _Read] = {}  # by (kind, session ID)
        self.warning: str | None = None  # about the herdr protocol, for the user

    def refresh(self, now: datetime | None = None, force: bool = False) -> list[AgentRow]:
        """Take a herdr snapshot and return the rows. Raises `HerdrError` when herdr
        cannot be reached; `force` re-reads idle agents too."""
        return self.update(self.source(), now, force)

    def update(
        self, snap: HerdrSnapshot, now: datetime | None = None, force: bool = False
    ) -> list[AgentRow]:
        """The rows for an already taken snapshot (for event-driven updates and tests)."""
        now = now or datetime.now(UTC)
        if self.started_at is None:
            self.started_at = now
        self.herdr = snap
        self._check_protocol(snap)

        rows = []
        live_panes, live_sessions = set(), set()
        for agent in snap.agents:
            live_panes.add(agent.pane_id)
            status = self._track_status(agent, now)
            details = None
            if agent.session_id:
                key = (agent.kind, agent.session_id)
                live_sessions.add(key)
                details = self._details(key, agent.status, now, force)
            rows.append(merge(agent, status, details))

        self._forget(live_panes, live_sessions)
        rows.sort(key=sort_key)
        return rows

    def _track_status(self, agent: HerdrAgent, now: datetime) -> _Status:
        prev = self._statuses.get(agent.pane_id)
        seq = agent.state_change_seq
        if prev is None:
            cur = _Status(agent.status, seq, now, at_least=True)
        elif agent.status != prev.status or (
            seq is not None and prev.seq is not None and seq != prev.seq
        ):
            cur = _Status(agent.status, seq, now, at_least=False)
        else:
            cur = prev
            cur.seq = seq if seq is not None else prev.seq
        self._statuses[agent.pane_id] = cur
        return cur

    def _details(
        self, key: tuple[str, str], status: str, now: datetime, force: bool
    ) -> SessionDetails | None:
        adapter = self.adapters.get(key[0])
        if adapter is None:
            return None
        last = self._reads.get(key)
        if (
            last is not None
            and not force
            and status == "idle"
            and last.status == "idle"
            and now - last.read_at < self.idle_refresh
        ):
            return last.details
        try:
            details = adapter.read(key[1], now)
        except Exception:  # Adapter.read() should not raise; a third-party one might.
            log.warning("%s adapter failed on session %s", key[0], key[1], exc_info=True)
            details = None
        self._reads[key] = _Read(details, now, status)
        return details

    def _forget(self, live_panes: set[str], live_sessions: set[tuple[str, str]]) -> None:
        for pane in self._statuses.keys() - live_panes:
            del self._statuses[pane]
        for key in self._reads.keys() - live_sessions:
            del self._reads[key]
            adapter = self.adapters.get(key[0])
            if adapter is None:
                continue
            try:
                adapter.forget(key[1])
            except Exception:
                log.warning("%s adapter failed to forget %s", key[0], key[1], exc_info=True)

    def _check_protocol(self, snap: HerdrSnapshot) -> None:
        """Set `warning` for a protocol drover was not tested with. herdr updates often,
        so drover keeps going; only a snapshot it cannot parse is an error."""
        if snap.protocol in herdr.SUPPORTED_PROTOCOLS:
            self.warning = None
            return
        known = ", ".join(str(p) for p in sorted(herdr.SUPPORTED_PROTOCOLS))
        warning = (
            f"herdr {snap.version or '?'} speaks protocol {snap.protocol}, drover was tested "
            f"with {known}; some data may be missing"
        )
        if warning != self.warning:
            log.info("%s", warning)
        self.warning = warning


def merge(agent: HerdrAgent, status: _Status, details: SessionDetails | None) -> AgentRow:
    """One row: session details where the adapter found them, herdr's data otherwise."""
    d = details or SessionDetails(session_id=agent.session_id or "")
    return AgentRow(
        kind=agent.kind,
        pane_id=agent.pane_id,
        workspace=agent.workspace,
        tab=agent.tab,
        status=agent.status,
        status_since=status.since,
        status_since_at_least=status.at_least,
        cwd=d.cwd or agent.cwd,
        branch=d.branch,
        title=d.title or agent.title,
        model=d.model,
        context=d.context,
        subagents=d.subagents,
        activity=d.activity,
        recent_tools=d.recent_tools,
        session_id=agent.session_id,
        updated_at=d.updated_at,
        focused=agent.focused,
        workflows=d.workflows,
    )


def sort_key(row: AgentRow) -> tuple:
    """blocked, working, done, unknown, idle; within a status the longest in it first,
    then the most recently active."""
    updated = row.updated_at.timestamp() if row.updated_at else float("-inf")
    return (
        STATUS_ORDER.get(row.status, STATUS_ORDER["unknown"]),
        row.status_since or _LATEST,
        -updated,
        row.workspace,
        row.pane_id,
    )
