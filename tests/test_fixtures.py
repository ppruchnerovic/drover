"""The fixtures parse, have the shape later tests rely on, and contain nothing private."""

import getpass
import json
from pathlib import Path

from drover.herdr import parse_snapshot

FIX = Path(__file__).parent / "fixtures"
CLAUDE_SID = "00000000-0000-4000-8000-00000000c1a0"
COPILOT_SID = "00000000-0000-4000-8000-00000000c0b1"
CLAUDE_WF_SID = "00000000-0000-4000-8000-00000000c1f0"


def test_no_private_strings():
    needles = {str(Path.home()), getpass.getuser()}
    for f in FIX.rglob("*"):
        if f.is_file() and f.name != "README.md":
            text = f.read_text(errors="replace")
            for n in needles:
                assert n not in text, f"{n!r} in {f}"


def test_every_jsonl_line_parses():
    for f in FIX.rglob("*.jsonl"):
        for line in f.read_text().splitlines():
            json.loads(line)


def test_herdr_snapshot_points_at_fixture_sessions():
    snap = parse_snapshot(json.loads((FIX / "herdr" / "snapshot.json").read_text()))
    by_sid = {a.session_id: a for a in snap.agents}
    assert by_sid[CLAUDE_SID].kind == "claude"
    assert by_sid[CLAUDE_SID].status == "working"
    assert by_sid[COPILOT_SID].kind == "copilot"
    assert by_sid[COPILOT_SID].status == "blocked"


def test_claude_subagent_states():
    sub = FIX / "claude" / CLAUDE_SID / "subagents"
    metas = {
        p.name.removesuffix(".meta.json"): json.loads(p.read_text())
        for p in sub.glob("*.meta.json")
    }
    assert len(metas) == 5
    assert [k for k, m in metas.items() if "finished" not in m] == ["agent-af556d2874087e283"]
    parent = (FIX / "claude" / f"{CLAUDE_SID}.jsonl").read_text()
    assert "<task-id>ad7d64ef125112435</task-id>" in parent
    assert "<status>failed</status>" in parent


def test_copilot_has_main_and_subagent_usage():
    events = [json.loads(line) for line in (FIX / "copilot" / COPILOT_SID / "events.jsonl").open()]
    usage = [e for e in events if e["type"] == "session.usage_record"]
    assert any("agentId" in e for e in usage)
    assert any("agentId" not in e for e in usage)
    types = {e["type"] for e in events}
    assert {"subagent.started", "subagent.completed", "tool.execution_start"} <= types


def test_claude_workflow_run_in_progress():
    """One run of seven agents, made a run in progress by tools/fixture_variants.py."""
    session = FIX / "claude" / CLAUDE_WF_SID
    run = session / "subagents" / "workflows" / "wf_60f8bd7b-aac"
    journal = [json.loads(line) for line in (run / "journal.jsonl").open()]
    types = [e["type"] for e in journal]
    assert types.count("started") == 7 and types.count("result") == 4
    assert types.count("failed") == 1 and types[0] == "launched"
    assert len(list(run.glob("agent-*.meta.json"))) == len(list(run.glob("agent-*.jsonl"))) == 7
    assert not (session / "workflows").exists()  # the run file is written at the end
    parent = (FIX / "claude" / f"{CLAUDE_WF_SID}.jsonl").read_text()
    assert '"async_launched"' in parent and "<task-notification>" not in parent
    end = json.loads((FIX / "claude-workflow-end" / "wf_60f8bd7b-aac.json").read_text())
    progress = [x["state"] for x in end["workflowProgress"] if x["type"] == "workflow_agent"]
    assert sorted(progress) == ["done"] * 6 + ["error"]
