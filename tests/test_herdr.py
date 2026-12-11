import subprocess

import pytest

from drover import herdr

RESPONSE = {
    "id": "cli:api:snapshot",
    "result": {
        "snapshot": {
            "version": "0.9.5",
            "protocol": 22,
            "workspaces": [{"workspace_id": "w1", "label": "alpha"}],
            "tabs": [{"tab_id": "w1:t1", "label": "1", "workspace_id": "w1"}],
            "agents": [
                {
                    "agent": "claude",
                    "agent_status": "working",
                    "agent_session": {"agent": "claude", "kind": "id", "value": "sess-1"},
                    "pane_id": "w1:p1",
                    "tab_id": "w1:t1",
                    "workspace_id": "w1",
                    "cwd": "/tmp/a",
                    "foreground_cwd": "/tmp/a/sub",
                    "terminal_title": "✳ Doing things",
                    "terminal_title_stripped": "Doing things",
                    "focused": True,
                    "state_change_seq": 7,
                },
                {"agent": "copilot", "agent_status": "idle", "pane_id": "w2:p1"},
            ],
        }
    },
}


def test_parse_snapshot_maps_fields():
    snap = herdr.parse_snapshot(RESPONSE)
    assert snap.version == "0.9.5"
    assert snap.protocol == 22
    a, b = snap.agents
    assert (a.kind, a.status, a.pane_id) == ("claude", "working", "w1:p1")
    assert (a.workspace, a.tab, a.cwd, a.title) == ("alpha", "1", "/tmp/a/sub", "Doing things")
    assert a.session_id == "sess-1"
    assert a.focused is True
    assert a.state_change_seq == 7
    # Missing fields fall back to defaults instead of raising.
    assert (b.kind, b.status, b.workspace, b.session_id) == ("copilot", "idle", "", None)


@pytest.mark.parametrize("bad", [{}, {"result": {}}, {"error": {"code": "x"}}])
def test_parse_snapshot_rejects_bad_shapes(bad):
    with pytest.raises(herdr.HerdrError):
        herdr.parse_snapshot(bad)


def fake_run(stdout="", returncode=0, stderr=""):
    def run(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], returncode, stdout, stderr)

    return run


def test_run_snapshot_errors(monkeypatch):
    monkeypatch.setattr(subprocess, "run", fake_run(returncode=1, stderr="no server"))
    with pytest.raises(herdr.HerdrError, match="no server"):
        herdr.run_snapshot()
    monkeypatch.setattr(subprocess, "run", fake_run(stdout="not json"))
    with pytest.raises(herdr.HerdrError, match="JSON"):
        herdr.run_snapshot()

    def missing(*a, **k):
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(herdr.HerdrError, match="not installed"):
        herdr.run_snapshot()


def test_focus_runs_agent_focus(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    herdr.focus("w1:p1")
    assert calls == [["herdr", "agent", "focus", "w1:p1"]]


def test_focus_errors(monkeypatch):
    def failing(args, **kwargs):
        return subprocess.CompletedProcess(args, 1, "", "no such pane\n")

    monkeypatch.setattr(subprocess, "run", failing)
    with pytest.raises(herdr.HerdrError, match="focus w1:p9 failed: no such pane"):
        herdr.focus("w1:p9")

    def missing(args, **kwargs):
        raise FileNotFoundError("herdr")

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(herdr.HerdrError, match="not installed"):
        herdr.focus("w1:p1")

    def slow(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 5)

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(herdr.HerdrError, match="timed out"):
        herdr.focus("w1:p1")


@pytest.mark.parametrize("pane_id", ["", "--help"])
def test_focus_refuses_what_is_not_a_pane_id(monkeypatch, pane_id):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("herdr was started"))
    with pytest.raises(herdr.HerdrError, match="not a pane ID"):
        herdr.focus(pane_id)
