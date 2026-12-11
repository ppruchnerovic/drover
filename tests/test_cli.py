import dataclasses
import json
import subprocess
from datetime import timedelta

import pytest
from conftest import FIX, NOW, fixture_snapshot, with_workflow_agent

from drover import cli, fmt
from drover.collector import Collector
from drover.config import Config


@pytest.fixture
def fixture_collector(monkeypatch, adapters):
    def make():
        return Collector(adapters=adapters, source=fixture_snapshot, config=Config())

    monkeypatch.setattr(cli, "make_collector", make)


def test_snapshot_json(fixture_collector, capsys):
    assert cli.main(["snapshot", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["herdr_version"], out["protocol"]) == ("0.9.5", 22)
    assert [a["status"] for a in out["agents"]] == ["blocked", "working", "idle", "idle", "idle"]
    claude = out["agents"][1]
    assert claude["model"] == "claude-opus-5-5"
    assert claude["context"]["window_tokens"] == 1_000_000
    assert len(claude["subagents"]) == 5
    # The CLI uses the real clock, so the fixture's running subagent is stale by now.
    states = [s["state"] for s in claude["subagents"]]
    assert claude["running_subagents"] == states.count("running") == 0
    assert claude["status_since_at_least"] is True


def test_snapshot_json_lists_workflow_agents(monkeypatch, adapters, capsys):
    def source():
        return with_workflow_agent(fixture_snapshot(), "wGH:p1")

    monkeypatch.setattr(
        cli, "make_collector", lambda: Collector(adapters=adapters, source=source, config=Config())
    )
    assert cli.main(["snapshot", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    (row,) = [a for a in out["agents"] if a["pane_id"] == "wGH:p1"]
    assert len(row["subagents"]) == 7
    assert {s["workflow"] for s in row["subagents"]} == {"wf_60f8bd7b-aac"}
    assert {s["agent_type"] for s in row["subagents"]} == {"workflow-subagent"}
    # The CLI uses the real clock: the fixture's running agents and its run are stale.
    states = sorted(s["state"] for s in row["subagents"])
    assert states == ["done"] * 4 + ["failed"] + ["unknown"] * 2
    (run,) = row["workflows"]
    assert (run["id"], run["name"], run["state"]) == (
        "wf_60f8bd7b-aac",
        "example-workflow",
        "unknown",
    )
    assert run["started_at"].startswith("2026-10-06T21:33")
    others = [a for a in out["agents"] if a["pane_id"] != "wGH:p1"]
    assert all(a["workflows"] == [] for a in others)


def test_snapshot_warns_about_an_unknown_protocol(monkeypatch, adapters, capsys):
    def source():
        return dataclasses.replace(fixture_snapshot(), protocol=23)

    monkeypatch.setattr(
        cli, "make_collector", lambda: Collector(adapters=adapters, source=source, config=Config())
    )
    assert cli.main(["snapshot", "--json"]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["protocol"] == 23
    assert err == (
        "drover: warning: herdr 0.9.5 speaks protocol 23, drover was tested with 22; "
        "some data may be missing\n"
    )


def test_snapshot_table(adapters):
    rows = Collector(adapters=adapters, source=fixture_snapshot, config=Config()).refresh(NOW)
    lines = cli.format_table(rows, NOW).splitlines()
    assert lines[0].split()[:4] == ["ST", "AGENT", "PROJECT", "/"]
    assert len(lines) == 6
    copilot, claude = lines[1], lines[2]
    assert copilot.startswith("▲   copilot  project  feature-x")
    assert "~5% 47k/1.0M" in copilot and "0/2" in copilot and "5m00" in copilot
    assert claude.startswith("●   claude")
    assert "opus-5.5" in claude and "1/5" in claude and "Bash: REDACTED" in claude
    assert lines[3].split()[:3] == ["·", "claude", "project"]
    assert lines[3].rstrip().endswith("—")  # no session file: no activity


def test_snapshot_table_from_cli(fixture_collector, capsys):
    assert cli.main(["snapshot"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 6


def fake_run(stdout="", returncode=0, stderr=""):
    def run(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], returncode, stdout, stderr)

    return run


def test_snapshot_reports_herdr_failure(monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "run", fake_run(returncode=1, stderr="boom"))
    monkeypatch.setattr(cli, "make_collector", lambda: Collector(adapters=[], config=Config()))
    assert cli.main(["snapshot"]) == 1
    assert "boom" in capsys.readouterr().err


def test_default_source_is_herdr(monkeypatch):
    response = (FIX / "herdr" / "snapshot.json").read_text()
    monkeypatch.setattr(subprocess, "run", fake_run(stdout=response))
    rows = Collector(adapters=[], config=Config()).refresh(NOW)
    assert [r.pane_id for r in rows][:2] == ["wFC:p1", "wBQ:p1"]


def test_status_for_marks_lower_bounds(adapters):
    rows = Collector(adapters=adapters, source=fixture_snapshot, config=Config()).refresh(NOW)
    assert fmt.status_for(rows[0], NOW + timedelta(minutes=4, seconds=12)) == "≥4m12"
