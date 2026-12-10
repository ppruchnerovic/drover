import json
import logging
from dataclasses import replace
from datetime import timedelta

import pytest
from conftest import CLAUDE_SID, CONFIG, NOW, fixture_snapshot

from drover import herdr
from drover.adapters.base import Adapter
from drover.collector import Collector
from drover.config import Config
from drover.model import SessionDetails


class FakeAdapter(Adapter):
    """Records its calls; returns a title naming the session, or raises."""

    def __init__(self, kind="claude", fail=()):
        self.kind = kind
        self.fail = set(fail)
        self.reads: list[str] = []
        self.forgotten: list[str] = []

    def _read(self, session_id, now):
        self.reads.append(session_id)
        if session_id in self.fail:
            raise RuntimeError("broken session file")
        return SessionDetails(session_id=session_id, title=f"title {session_id}")

    def forget(self, session_id):
        self.forgotten.append(session_id)


def agent(pane="w1:p1", status="idle", sid="s1", kind="claude", seq=1) -> herdr.HerdrAgent:
    return herdr.HerdrAgent(
        kind=kind,
        status=status,
        pane_id=pane,
        workspace_id="w1",
        workspace="ws",
        tab_id="w1:t1",
        tab="1",
        cwd="/herdr/cwd",
        title="terminal title",
        focused=False,
        session_id=sid,
        state_change_seq=seq,
    )


def snap(*agents, protocol=22) -> herdr.HerdrSnapshot:
    return herdr.HerdrSnapshot(version="0.9.5", protocol=protocol, agents=list(agents))


def collector(*adapters, idle_seconds=30.0) -> Collector:
    config = Config(idle_refresh_seconds=idle_seconds)
    return Collector(adapters=adapters, source=fixture_snapshot, config=config)


def test_merges_fixture_sessions(adapters):
    rows = Collector(adapters=adapters, source=fixture_snapshot, config=CONFIG).refresh(NOW)
    # blocked first, then working, then idle
    assert [(r.kind, r.status) for r in rows] == [
        ("copilot", "blocked"),
        ("claude", "working"),
        ("claude", "idle"),
        ("claude", "idle"),
        ("claude", "idle"),
    ]
    copilot, claude = rows[0], rows[1]

    assert (claude.pane_id, claude.workspace, claude.tab) == ("wBQ:p1", "workspace-1", "1")
    assert claude.session_id == CLAUDE_SID
    assert claude.model == "claude-opus-5-5"
    assert claude.context.used_tokens > 0 and claude.context.exact is False
    assert claude.title == "REDACTED"  # the ai-title, not herdr's terminal title
    assert claude.branch == "feature-x"
    assert claude.activity == "Bash: REDACTED"
    assert sorted(s.state for s in claude.subagents) == [
        "done",
        "done",
        "done",
        "failed",
        "running",
    ]
    assert claude.running_subagents == 1
    assert claude.updated_at == NOW - timedelta(minutes=5)

    assert copilot.model == "claude-opus-5.5"
    assert copilot.context.used_tokens == 46841
    assert copilot.title == "Example session"
    assert [s.state for s in copilot.subagents] == ["done", "done"]

    # Sessions without files: herdr's data only.
    idle = rows[2]
    assert (idle.title, idle.cwd, idle.model, idle.context) == (
        "Example task",
        "/work/project",
        None,
        None,
    )
    assert idle.subagents == [] and idle.updated_at is None

    for r in rows:
        assert (r.status_since, r.status_since_at_least) == (NOW, True)


def test_rows_serialize_to_json(adapters):
    rows = Collector(adapters=adapters, source=fixture_snapshot, config=CONFIG).refresh(NOW)
    data = json.loads(json.dumps([r.to_dict() for r in rows]))
    claude = data[1]
    assert claude["status_since"] == NOW.isoformat()
    assert claude["context"]["percent"] == pytest.approx(rows[1].context.percent)
    assert claude["running_subagents"] == 1
    assert claude["subagents"][0]["started_at"].startswith("2026-")


def test_status_since_tracks_changes():
    c = collector(FakeAdapter())
    t0 = NOW
    (row,) = c.update(snap(agent(status="working", seq=5)), t0)
    assert (row.status_since, row.status_since_at_least) == (t0, True)

    (row,) = c.update(snap(agent(status="working", seq=5)), t0 + timedelta(seconds=5))
    assert (row.status_since, row.status_since_at_least) == (t0, True)

    t2 = t0 + timedelta(seconds=10)
    (row,) = c.update(snap(agent(status="done", seq=6)), t2)
    assert (row.status_since, row.status_since_at_least) == (t2, False)

    # Same status, new sequence number: it changed and came back between two refreshes.
    t3 = t0 + timedelta(seconds=15)
    (row,) = c.update(snap(agent(status="done", seq=9)), t3)
    assert (row.status_since, row.status_since_at_least) == (t3, False)

    # A missing sequence number does not count as a change.
    (row,) = c.update(snap(agent(status="done", seq=None)), t3 + timedelta(seconds=5))
    assert row.status_since == t3


def test_new_pane_after_start_is_a_lower_bound():
    c = collector(FakeAdapter())
    c.update(snap(agent(pane="w1:p1")), NOW)
    t1 = NOW + timedelta(seconds=5)
    rows = c.update(snap(agent(pane="w1:p1"), agent(pane="w2:p1", sid="s2")), t1)
    new = next(r for r in rows if r.pane_id == "w2:p1")
    assert (new.status_since, new.status_since_at_least) == (t1, True)


def test_idle_agents_are_read_every_30s():
    fake = FakeAdapter()
    c = collector(fake)
    s = snap(agent(pane="w1:p1", sid="idle1"), agent(pane="w2:p1", sid="busy", status="working"))
    c.update(s, NOW)
    assert sorted(fake.reads) == ["busy", "idle1"]

    fake.reads.clear()
    rows = c.update(s, NOW + timedelta(seconds=10))
    assert fake.reads == ["busy"]
    idle = next(r for r in rows if r.session_id == "idle1")
    assert idle.title == "title idle1"  # the cached details are reused

    fake.reads.clear()
    c.update(s, NOW + timedelta(seconds=10), force=True)
    assert sorted(fake.reads) == ["busy", "idle1"]

    fake.reads.clear()
    c.update(s, NOW + timedelta(seconds=39))  # 29 s after the forced read
    assert fake.reads == ["busy"]
    c.update(s, NOW + timedelta(seconds=40))
    assert sorted(fake.reads) == ["busy", "busy", "idle1"]


def test_status_change_reads_at_once():
    fake = FakeAdapter()
    c = collector(fake)
    c.update(snap(agent(status="idle")), NOW)
    fake.reads.clear()
    c.update(snap(agent(status="working", seq=2)), NOW + timedelta(seconds=1))
    assert fake.reads == ["s1"]
    # Just turned idle: read once more, so the final state is shown.
    fake.reads.clear()
    c.update(snap(agent(status="idle", seq=3)), NOW + timedelta(seconds=2))
    assert fake.reads == ["s1"]
    fake.reads.clear()
    c.update(snap(agent(status="idle", seq=3)), NOW + timedelta(seconds=3))
    assert fake.reads == []


class RaisingAdapter(Adapter):
    """An adapter that breaks the contract: read() itself raises."""

    kind = "copilot"

    def read(self, session_id, now=None):
        raise RuntimeError("boom")

    def _read(self, session_id, now):  # pragma: no cover - never called
        return None


def test_failing_adapter_keeps_other_rows(caplog):
    fake = FakeAdapter(fail={"bad"})
    c = collector(fake, RaisingAdapter())
    s = snap(
        agent(pane="w1:p1", sid="bad"),
        agent(pane="w2:p1", sid="good"),
        agent(pane="w3:p1", sid="cp", kind="copilot"),
    )
    with caplog.at_level(logging.WARNING):
        rows = {r.session_id: r for r in c.update(s, NOW)}
    assert rows["good"].title == "title good"
    assert rows["bad"].title == "terminal title"  # herdr's data only
    assert rows["bad"].cwd == "/herdr/cwd"
    assert rows["cp"].title == "terminal title"
    assert "copilot adapter failed on session cp" in caplog.text


def test_unknown_kind_and_missing_session_give_herdr_rows():
    fake = FakeAdapter()
    c = collector(fake)
    rows = c.update(snap(agent(pane="w1:p1", kind="codex"), agent(pane="w2:p1", sid=None)), NOW)
    assert [r.title for r in rows] == ["terminal title", "terminal title"]
    assert fake.reads == []


def test_gone_sessions_are_forgotten():
    fake = FakeAdapter()
    c = collector(fake)
    c.update(snap(agent(pane="w1:p1", sid="a"), agent(pane="w2:p1", sid="b")), NOW)
    t1 = NOW + timedelta(seconds=5)
    c.update(snap(agent(pane="w1:p1", sid="a2")), t1)  # new session in pane 1, pane 2 gone
    assert sorted(fake.forgotten) == ["a", "b"]

    # The pane comes back: its status is new to drover again.
    t2 = NOW + timedelta(seconds=10)
    rows = c.update(snap(agent(pane="w1:p1", sid="a2"), agent(pane="w2:p1", sid="b")), t2)
    back = next(r for r in rows if r.pane_id == "w2:p1")
    assert (back.status_since, back.status_since_at_least) == (t2, True)


def test_sort_order_within_a_status():
    c = collector(FakeAdapter())
    c.update(snap(agent(pane="w1:p1", status="working", sid="old")), NOW)
    rows = c.update(
        snap(
            agent(pane="w2:p1", status="working", sid="new"),
            agent(pane="w1:p1", status="working", sid="old"),
            agent(pane="w3:p1", status="done", sid="d"),
            agent(pane="w4:p1", status="weird", sid="u"),
            agent(pane="w5:p1", status="blocked", sid="b"),
        ),
        NOW + timedelta(seconds=5),
    )
    # blocked, working (longest in state first), done, unrecognized as unknown
    assert [r.session_id for r in rows] == ["b", "old", "new", "d", "u"]


def test_unknown_protocol_sets_a_warning():
    c = collector(FakeAdapter())
    (row,) = c.update(snap(agent(), protocol=99), NOW)
    assert c.warning == (
        "herdr 0.9.5 speaks protocol 99, drover was tested with 22; some data may be missing"
    )
    assert row.pane_id == "w1:p1"  # it keeps going
    assert c.herdr.protocol == 99
    assert c.started_at == NOW
    c.update(snap(agent()), NOW)
    assert c.warning is None


def test_refresh_calls_the_source():
    fake = FakeAdapter()
    calls = []

    def source():
        calls.append(1)
        return snap(agent())

    c = Collector(adapters=[fake], source=source, config=CONFIG)
    (row,) = c.refresh(NOW)
    assert calls == [1] and row.title == "title s1"


def test_herdr_failure_propagates():
    def source():
        raise herdr.HerdrError("no server")

    c = Collector(adapters=[], source=source, config=CONFIG)
    with pytest.raises(herdr.HerdrError):
        c.refresh(NOW)


def test_live_row_fields_match_snapshot_agent():
    # merge() keeps every herdr field the UI needs.
    a = replace(agent(), focused=True)
    (row,) = collector(FakeAdapter()).update(snap(a), NOW)
    assert (row.kind, row.pane_id, row.workspace, row.tab, row.focused) == (
        "claude",
        "w1:p1",
        "ws",
        "1",
        True,
    )
