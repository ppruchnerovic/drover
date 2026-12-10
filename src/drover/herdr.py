"""Read live agent state from herdr, and focus an agent's pane.

- `snapshot()` runs `herdr api snapshot` as a subprocess.
- `EventStream` subscribes to herdr's events over the API socket (`events.subscribe`),
  so that status changes arrive without waiting for the next snapshot poll.
- `focus` is the only action drover takes in herdr.

The socket speaks newline-delimited JSON: a request `{"id", "method", "params"}`, then
one response line `{"id", "result"}` or `{"id", "error": {"code", "message"}}`. herdr
closes the connection after one response, except for `events.subscribe`: after its
`{"type": "subscription_started"}` result it keeps the connection open and writes one
`{"event", "data"}` line per event (protocol 22, herdr 0.9.5; `herdr api schema --json`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SUPPORTED_PROTOCOLS = {22}

# Events that can change the agent list or its labels, subscribed for every pane.
# `pane.agent_status_changed` needs a `pane_id`, so it is subscribed once per agent pane.
GLOBAL_EVENTS = (
    "pane.created",
    "pane.closed",
    "pane.exited",
    "pane.agent_detected",
    "tab.created",
    "tab.closed",
    "tab.renamed",
    "workspace.created",
    "workspace.closed",
    "workspace.renamed",
)
STATUS_EVENT = "pane.agent_status_changed"
# Longest event line read; herdr's status events are a few hundred bytes.
MAX_LINE = 1 << 20


class HerdrError(RuntimeError):
    """herdr is not installed, not running, or returned something unexpected."""


@dataclass(frozen=True)
class HerdrAgent:
    kind: str
    status: str
    pane_id: str
    workspace_id: str
    workspace: str
    tab_id: str
    tab: str
    cwd: str
    title: str
    focused: bool
    session_id: str | None
    state_change_seq: int | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class HerdrSnapshot:
    version: str | None
    protocol: int | None
    agents: list[HerdrAgent]

    def to_dict(self) -> dict[str, Any]:
        return {
            "herdr_version": self.version,
            "protocol": self.protocol,
            "agents": [a.to_dict() for a in self.agents],
        }


def run_snapshot(timeout: float = 5.0) -> dict[str, Any]:
    """Run `herdr api snapshot` and return the parsed JSON response."""
    try:
        proc = subprocess.run(
            ["herdr", "api", "snapshot"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise HerdrError("herdr is not installed or not on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise HerdrError(f"herdr api snapshot timed out after {timeout}s") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"exit code {proc.returncode}"
        raise HerdrError(f"herdr api snapshot failed: {detail}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise HerdrError("herdr api snapshot did not return JSON") from exc


def parse_snapshot(response: dict[str, Any]) -> HerdrSnapshot:
    """Turn a `herdr api snapshot` response into a HerdrSnapshot."""
    if "error" in response:
        raise HerdrError(f"herdr returned an error: {response['error']}")
    try:
        snap = response["result"]["snapshot"]
    except (KeyError, TypeError) as exc:
        raise HerdrError("unexpected herdr snapshot shape") from exc

    workspaces = {w.get("workspace_id"): w.get("label", "") for w in snap.get("workspaces", [])}
    tabs = {t.get("tab_id"): t.get("label", "") for t in snap.get("tabs", [])}

    agents = []
    for a in snap.get("agents", []):
        session = a.get("agent_session") or {}
        agents.append(
            HerdrAgent(
                kind=a.get("agent", "unknown"),
                status=a.get("agent_status", "unknown"),
                pane_id=a.get("pane_id", ""),
                workspace_id=a.get("workspace_id", ""),
                workspace=workspaces.get(a.get("workspace_id"), ""),
                tab_id=a.get("tab_id", ""),
                tab=tabs.get(a.get("tab_id"), ""),
                cwd=a.get("foreground_cwd") or a.get("cwd", ""),
                title=a.get("terminal_title_stripped") or a.get("terminal_title", ""),
                focused=bool(a.get("focused", False)),
                session_id=session.get("value") if session.get("kind") == "id" else None,
                state_change_seq=a.get("state_change_seq"),
            )
        )
    return HerdrSnapshot(version=snap.get("version"), protocol=snap.get("protocol"), agents=agents)


def snapshot(timeout: float = 5.0) -> HerdrSnapshot:
    return parse_snapshot(run_snapshot(timeout))


def focus(pane_id: str, timeout: float = 5.0) -> None:
    """Make herdr show an agent's pane: `herdr agent focus <pane_id>`."""
    if not pane_id or pane_id.startswith("-"):
        raise HerdrError(f"not a pane ID: {pane_id!r}")
    try:
        proc = subprocess.run(
            ["herdr", "agent", "focus", pane_id],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise HerdrError("herdr is not installed or not on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise HerdrError(f"herdr agent focus timed out after {timeout}s") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"exit code {proc.returncode}"
        raise HerdrError(f"herdr agent focus {pane_id} failed: {detail}")


def socket_path() -> Path:
    """herdr's API socket: `$HERDR_SOCKET_PATH` (set inside herdr panes), else the default
    session's `~/.config/herdr/herdr.sock`."""
    if path := os.environ.get("HERDR_SOCKET_PATH"):
        return Path(path)
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "herdr" / "herdr.sock"


def subscriptions(pane_ids: Iterable[str]) -> list[dict[str, str]]:
    """The `events.subscribe` list: the global events plus a status event per pane."""
    subs = [{"type": event} for event in GLOBAL_EVENTS]
    subs += [{"type": STATUS_EVENT, "pane_id": pane} for pane in sorted(set(pane_ids))]
    return subs


class EventStream:
    """An open `events.subscribe` connection; iterate it for the events.

    `await EventStream.open(pane_ids)` connects and waits for herdr to confirm the
    subscription. Iterating gives each event as a dict (`{"event": ..., "data": ...}`)
    and ends when herdr closes the connection (server stopped or restarted). Lines that
    are not JSON objects with an `event` are skipped. `aclose()` closes the connection.
    """

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, pane_ids: frozenset
    ):
        self._reader = reader
        self._writer = writer
        self.pane_ids = pane_ids  # the panes whose status events are subscribed

    @classmethod
    async def open(
        cls, pane_ids: Iterable[str], path: Path | None = None, timeout: float = 5.0
    ) -> EventStream:
        """Subscribe. Raises `HerdrError` when herdr cannot be reached or refuses."""
        path = path or socket_path()
        pane_ids = frozenset(pane_ids)
        try:
            async with asyncio.timeout(timeout):
                reader, writer = await asyncio.open_unix_connection(path, limit=MAX_LINE)
        except (OSError, TimeoutError) as exc:
            raise HerdrError(f"cannot connect to the herdr socket {path}: {exc}") from exc
        stream = cls(reader, writer, pane_ids)
        try:
            async with asyncio.timeout(timeout):
                await stream._subscribe()
        except BaseException as exc:
            await stream.aclose()
            if isinstance(exc, OSError | TimeoutError | ValueError):
                raise HerdrError(f"events.subscribe failed: {exc!r}") from exc
            raise
        return stream

    async def _subscribe(self) -> None:
        request = {
            "id": "drover:events",
            "method": "events.subscribe",
            "params": {"subscriptions": subscriptions(self.pane_ids)},
        }
        self._writer.write(json.dumps(request).encode() + b"\n")
        await self._writer.drain()
        line = await self._reader.readline()
        if not line:
            raise HerdrError("herdr closed the connection before answering events.subscribe")
        response = json.loads(line)
        if not isinstance(response, dict):
            raise HerdrError("unexpected events.subscribe response")
        if "error" in response:
            error = response["error"]
            message = error.get("message", error) if isinstance(error, dict) else error
            raise HerdrError(f"herdr refused events.subscribe: {message}")
        result = response.get("result")
        if not isinstance(result, dict) or result.get("type") != "subscription_started":
            raise HerdrError("unexpected events.subscribe response")

    def __aiter__(self) -> EventStream:
        return self

    async def __anext__(self) -> dict[str, Any]:
        """The next event. Raises `StopAsyncIteration` at the end of the connection, and
        `OSError` or `ValueError` (a line over `MAX_LINE`) when it breaks."""
        while line := await self._reader.readline():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and isinstance(event.get("event"), str):
                return event
        raise StopAsyncIteration

    async def aclose(self) -> None:
        self._writer.close()
        with contextlib.suppress(OSError):
            await self._writer.wait_closed()
