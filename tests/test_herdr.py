import json
import subprocess

import pytest

from drover import cli, herdr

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


def test_cli_snapshot_json(monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "run", fake_run(stdout=json.dumps(RESPONSE)))
    assert cli.main(["snapshot", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["protocol"] == 22
    assert [a["kind"] for a in out["agents"]] == ["claude", "copilot"]


def test_cli_snapshot_table(monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "run", fake_run(stdout=json.dumps(RESPONSE)))
    assert cli.main(["snapshot"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["STATUS", "AGENT", "WORKSPACE", "PANE", "TITLE"]
    assert "Doing things" in lines[1]


def test_cli_snapshot_reports_herdr_failure(monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "run", fake_run(returncode=1, stderr="boom"))
    assert cli.main(["snapshot"]) == 1
    assert "boom" in capsys.readouterr().err


def test_cli_no_command(capsys):
    assert cli.main([]) == 0
    assert "TUI not built yet" in capsys.readouterr().err
