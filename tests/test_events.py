"""herdr events: the socket client, and how the UI reacts to events and to herdr restarts.

A `FakeHerdr` serves `events.subscribe` on a Unix socket the way herdr 0.9.5 does: one
JSON request line, a `subscription_started` (or error) line, then one line per event.
"""

import asyncio
import contextlib
import json
import shutil
import tempfile
import time
from pathlib import Path

import pytest
from conftest import NOW
from test_ui import CLAUDE, CONFIG, COPILOT, IDLE, RecordingCollector, Source, settle, static
from test_ui import table as agent_table

from drover import herdr
from drover.herdr import EventStream, HerdrError
from drover.ui.app import DroverApp
from drover.ui.table import FOLD_KEY


class FakeHerdr:
    def __init__(self, path: Path):
        self.path = path
        self.requests: list[dict] = []
        self.refuse: str | None = None  # answer events.subscribe with this error
        self._writers: list[asyncio.StreamWriter] = []
        self._server: asyncio.Server | None = None

    async def start(self):
        self._server = await asyncio.start_unix_server(self._handle, path=self.path)

    async def stop(self):
        """Like a stopped herdr server: close the socket and every connection."""
        assert self._server is not None
        self._server.close()
        for w in self._writers:
            w.close()
        self._writers.clear()
        await self._server.wait_closed()
        self.path.unlink(missing_ok=True)

    async def _handle(self, reader, writer):
        request = json.loads(await reader.readline())
        self.requests.append(request)
        if self.refuse:
            answer = {"id": request["id"], "error": {"code": "x", "message": self.refuse}}
            writer.write(json.dumps(answer).encode() + b"\n")
            writer.close()
            return
        answer = {"id": request["id"], "result": {"type": "subscription_started"}}
        writer.write(json.dumps(answer).encode() + b"\n")
        self._writers.append(writer)

    async def send(self, line: bytes | dict):
        if isinstance(line, dict):
            line = json.dumps(line).encode()
        for w in self._writers:
            if not w.is_closing():
                w.write(line + b"\n")
                await w.drain()

    def status_panes(self, request: dict) -> list[str]:
        subs = request["params"]["subscriptions"]
        return [s["pane_id"] for s in subs if s["type"] == herdr.STATUS_EVENT]


def status_event(pane_id: str, status: str) -> dict:
    data = {"pane_id": pane_id, "workspace_id": pane_id.split(":")[0], "agent_status": status}
    return {"event": herdr.STATUS_EVENT, "data": data}


@pytest.fixture
async def fake_herdr():
    # A short directory: Unix socket paths are limited to ~100 bytes.
    tmp = Path(tempfile.mkdtemp(prefix="drover-"))
    server = FakeHerdr(tmp / "herdr.sock")
    await server.start()
    yield server
    with contextlib.suppress(AssertionError):
        await server.stop()
    shutil.rmtree(tmp, ignore_errors=True)


async def until(pilot, predicate, timeout=2.0):
    """Let the app run until `predicate()` holds; fail after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        await pilot.pause(0.01)


# The client


def test_socket_path(monkeypatch, tmp_path):
    monkeypatch.setenv("HERDR_SOCKET_PATH", "/run/h.sock")
    assert herdr.socket_path() == Path("/run/h.sock")
    monkeypatch.delenv("HERDR_SOCKET_PATH")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert herdr.socket_path() == tmp_path / "herdr" / "herdr.sock"


def test_subscriptions():
    subs = herdr.subscriptions(["w2:p1", "w1:p1", "w2:p1"])
    assert {"type": "pane.agent_detected"} in subs
    assert {"type": "pane.closed"} in subs
    assert subs[-2:] == [
        {"type": "pane.agent_status_changed", "pane_id": "w1:p1"},
        {"type": "pane.agent_status_changed", "pane_id": "w2:p1"},
    ]


async def test_stream_yields_events_and_ends_with_the_connection(fake_herdr):
    stream = await EventStream.open(["w1:p1"], path=fake_herdr.path)
    (request,) = fake_herdr.requests
    assert request["method"] == "events.subscribe"
    assert fake_herdr.status_panes(request) == ["w1:p1"]

    await fake_herdr.send(b"not json")
    await fake_herdr.send(b'["no", "event"]')
    await fake_herdr.send(status_event("w1:p1", "working"))
    event = await anext(stream)
    assert event["data"] == {"pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "working"}

    await fake_herdr.stop()
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    await stream.aclose()


async def test_refused_subscription(fake_herdr):
    fake_herdr.refuse = "invalid request: missing field `pane_id`"
    with pytest.raises(HerdrError, match=r"refused events\.subscribe: invalid request"):
        await EventStream.open([], path=fake_herdr.path)


async def test_no_server(tmp_path):
    with pytest.raises(HerdrError, match="cannot connect"):
        await EventStream.open([], path=tmp_path / "missing.sock")


# The app


@pytest.fixture
def events_app(adapters, fake_herdr):
    source = Source()
    collector = RecordingCollector(adapters=adapters, source=source, config=CONFIG)

    def events(panes):
        return EventStream.open(panes, path=fake_herdr.path, timeout=1.0)

    app = DroverApp(
        collector=collector, config=CONFIG, clock=lambda: NOW, focus=print, events=events
    )
    app.source = source
    return app


async def test_status_event_refreshes_at_once(events_app, fake_herdr):
    app = events_app
    async with app.run_test(size=(140, 30)) as pilot:
        await until(pilot, lambda: app.events_live)
        await settle(pilot)
        # Subscribed after the first refresh, with every agent pane.
        assert sorted(fake_herdr.status_panes(fake_herdr.requests[-1])) == sorted(
            [COPILOT, CLAUDE, *IDLE]
        )
        assert static(app, "#clock") == NOW.astimezone().strftime("%H:%M:%S")

        # The poll is an hour away (CONFIG): only the event can bring the change.
        refreshes = len(app.collector.forced)
        app.source.set_status(IDLE[0], "blocked")
        await fake_herdr.send(status_event(IDLE[0], "blocked"))
        await until(pilot, lambda: agent_table(app).keys[:2] == [COPILOT, IDLE[0]])
        assert len(app.collector.forced) > refreshes
        assert app.collector.forced[-1] is False  # idle agents are not all re-read


async def test_new_agent_pane_subscribes_again(events_app, fake_herdr):
    app = events_app
    async with app.run_test(size=(140, 30)) as pilot:
        await until(pilot, lambda: app.events_live)
        await settle(pilot)
        subscribed = len(fake_herdr.requests)

        # A pane goes away: the next refresh (from its pane.closed event) changes the
        # agent panes, and drover subscribes for the ones left.
        snap = app.source.snap
        app.source.snap = type(snap)(
            snap.version, snap.protocol, [a for a in snap.agents if a.pane_id != IDLE[0]]
        )
        await fake_herdr.send({"event": "pane.closed", "data": {"pane_id": IDLE[0]}})
        await until(pilot, lambda: len(fake_herdr.requests) > subscribed)
        assert IDLE[0] not in fake_herdr.status_panes(fake_herdr.requests[-1])
        await until(pilot, lambda: app.events_live)


async def test_herdr_restart(events_app, fake_herdr):
    app = events_app
    async with app.run_test(size=(140, 30)) as pilot:
        await until(pilot, lambda: app.events_live)
        await settle(pilot)

        # herdr stops: the stream ends, drover refreshes at once and shows the error.
        app.source.error = HerdrError("herdr api snapshot failed: no server")
        await fake_herdr.stop()
        await until(pilot, lambda: not app.events_live and app.error is not None)
        await settle(pilot)
        assert "no server · showing the last data" in static(app, "#error")
        assert static(app, "#clock").startswith("polling  ")
        assert agent_table(app).keys == [COPILOT, CLAUDE, FOLD_KEY]

        # It comes back: the next successful poll subscribes again.
        app.source.error = None
        await fake_herdr.start()
        app.request_refresh()  # what the poll timer calls
        await until(pilot, lambda: app.events_live and app.error is None)
        assert not static(app, "#clock").startswith("polling")
        app.source.set_status(CLAUDE, "done")
        await fake_herdr.send(status_event(CLAUDE, "done"))
        await until(pilot, lambda: app.rows[1].pane_id == CLAUDE and app.rows[1].status == "done")
        assert app.is_running


async def test_refused_subscription_falls_back_to_polling(events_app, fake_herdr):
    fake_herdr.refuse = "unknown method"
    app = events_app
    async with app.run_test(size=(140, 30)) as pilot:
        await until(pilot, lambda: len(fake_herdr.requests) == 1)
        await settle(pilot)
        assert not app.events_live
        assert static(app, "#clock").startswith("polling  ")
        assert agent_table(app).keys == [COPILOT, CLAUDE, FOLD_KEY]
        # Every successful poll tries again.
        fake_herdr.refuse = None
        app.request_refresh()
        await until(pilot, lambda: app.events_live)


async def test_unknown_protocol_is_shown_and_drover_keeps_going(events_app):
    app = events_app
    snap = app.source.snap
    app.source.snap = type(snap)(snap.version, 23, snap.agents)
    async with app.run_test(size=(140, 30)) as pilot:
        await until(pilot, lambda: app.rows is not None)
        await settle(pilot)
        assert app.query_one("#warning").display
        assert static(app, "#warning") == (
            "herdr 0.9.5 speaks protocol 23, drover was tested with 22; some data may be missing"
        )
        assert agent_table(app).keys == [COPILOT, CLAUDE, FOLD_KEY]
