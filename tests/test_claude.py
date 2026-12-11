import json
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from drover.adapters.base import Adapter
from drover.adapters.claude import (
    ClaudeAdapter,
    describe_tool,
    subagent_state,
    workflow_agent_state,
)
from drover.config import Config
from drover.statusline_cache import read_statusline_cache

FIX = Path(__file__).parent / "fixtures" / "claude"
SID = "00000000-0000-4000-8000-00000000c1a0"
NOW = datetime(2026, 10, 21, 9, 0, tzinfo=UTC)
RUNNING = "af556d2874087e283"
FAILED = "ad7d64ef125112435"


@pytest.fixture
def projects(tmp_path):
    """A copy of the fixture in a ~/.claude/projects layout, all files 5 minutes old."""
    slug = tmp_path / "-work-project"
    shutil.copytree(FIX, slug)
    for p in slug.rglob("*"):
        set_mtime(p, NOW - timedelta(minutes=5))
    return tmp_path


def set_mtime(path: Path, when: datetime) -> None:
    os.utime(path, (when.timestamp(), when.timestamp()))


def transcript(projects: Path) -> Path:
    return projects / "-work-project" / f"{SID}.jsonl"


def subagent_jsonl(projects: Path, agent_id: str) -> Path:
    return projects / "-work-project" / SID / "subagents" / f"agent-{agent_id}.jsonl"


def append(path: Path, *entries: dict) -> None:
    with path.open("a") as f:
        for e in entries:
            f.write(json.dumps(e) + "\n")


def assistant(msg_id: str, model: str, tokens: tuple[int, int, int], **extra) -> dict:
    inp, create, read = tokens
    return {
        "type": "assistant",
        "isSidechain": False,
        "message": {
            "id": msg_id,
            "model": model,
            "content": extra.pop("content", []),
            "usage": {
                "input_tokens": inp,
                "cache_creation_input_tokens": create,
                "cache_read_input_tokens": read,
                "output_tokens": 99,
            },
        },
        **extra,
    }


def adapter(projects: Path, **config) -> ClaudeAdapter:
    return ClaudeAdapter(
        projects_dir=projects, config=Config(**config), cache_dir=projects / "cache"
    )


def expected_context(path: Path) -> int:
    """The context formula applied by hand to the last main-thread assistant entry."""
    last = None
    for line in path.read_text().splitlines():
        e = json.loads(line)
        if (
            e.get("type") == "assistant"
            and not e.get("isSidechain")
            and e["message"].get("model") != "<synthetic>"
        ):
            last = e["message"]["usage"]
    return (
        last["input_tokens"] + last["cache_creation_input_tokens"] + last["cache_read_input_tokens"]
    )


def test_main_thread_details(projects):
    d = adapter(projects).read(SID, NOW)
    assert d.session_id == SID
    assert d.model == "claude-opus-5-5"
    assert d.context.used_tokens == expected_context(transcript(projects)) == 52936
    assert d.context.window_tokens == 1_000_000
    assert d.context.exact is False
    assert d.context.percent == pytest.approx(5.2936)
    assert (d.title, d.cwd, d.branch) == ("REDACTED", "/work/project", "feature-x")
    assert d.activity == "Bash: REDACTED"
    assert len(d.recent_tools) == 5
    assert d.recent_tools[-1] == d.activity
    assert d.updated_at == NOW - timedelta(minutes=5)


def test_subagent_states(projects):
    subs = {s.id: s for s in adapter(projects).read(SID, NOW).subagents}
    assert len(subs) == 5
    assert subs[RUNNING].state == "running"
    assert subs[FAILED].state == "failed"
    assert sorted(s.state for s in subs.values()) == ["done", "done", "done", "failed", "running"]
    for s in subs.values():
        assert s.agent_type == "general-purpose"
        assert s.model == "claude-opus-5-5"  # not in meta, taken from the subagent's jsonl
        assert s.name == "REDACTED"
        assert s.tokens and s.tokens > 0
        assert s.started_at.date() == NOW.date()
    assert subs[RUNNING].tokens == 36583
    assert [s.started_at for s in subs.values()] == sorted(s.started_at for s in subs.values())


def test_stale_running_subagent_becomes_unknown(projects):
    set_mtime(subagent_jsonl(projects, RUNNING), NOW - timedelta(minutes=31))
    subs = {s.id: s for s in adapter(projects).read(SID, NOW).subagents}
    assert subs[RUNNING].state == "unknown"
    # the cutoff is configurable
    subs = {s.id: s for s in adapter(projects, subagent_stale_minutes=60).read(SID, NOW).subagents}
    assert subs[RUNNING].state == "running"


@pytest.mark.parametrize(
    ("meta", "notification", "age_min", "state"),
    [
        ({"finished": True}, None, 999, "done"),
        ({"finished": True}, "failed", 0, "failed"),
        ({}, "killed", 0, "failed"),
        ({}, "completed", 999, "done"),
        ({}, None, 10, "running"),
        ({}, None, 31, "unknown"),
        ({"finished": False}, None, 31, "unknown"),
    ],
)
def test_subagent_state_rules(meta, notification, age_min, state):
    mtime = NOW - timedelta(minutes=age_min)
    assert subagent_state(meta, notification, mtime, NOW, timedelta(minutes=30)) == state
    assert subagent_state({}, None, None, NOW, timedelta(minutes=30)) == "unknown"


def test_incremental_updates(projects):
    a = adapter(projects)
    path = transcript(projects)
    a.read(SID, NOW)
    offset = a._sessions[SID].tail.offset

    append(
        path,
        assistant(
            "msg_new",
            "claude-fable-5-2",
            (1, 2000, 100_000),
            content=[
                {
                    "type": "tool_use",
                    "id": "tu1",
                    "name": "Edit",
                    "input": {"file_path": "/work/project/src/app.py"},
                }
            ],
        ),
        {"type": "ai-title", "aiTitle": "New title"},
    )
    d = a.read(SID, NOW)
    assert a._sessions[SID].tail.offset > offset
    assert d.model == "claude-fable-5-2"
    assert d.context.used_tokens == 102_001
    assert d.activity == "Edit: src/app.py"
    assert d.title == "New title"
    assert len(d.recent_tools) == 5

    # A half-written line waits until it is complete.
    line = json.dumps(assistant("msg_x", "claude-opus-5-5", (0, 0, 7)))
    with path.open("a") as f:
        f.write(line[:20])
    assert a.read(SID, NOW).context.used_tokens == 102_001
    with path.open("a") as f:
        f.write(line[20:] + "\n")
    assert a.read(SID, NOW).context.used_tokens == 7


def test_same_tool_call_counted_once(projects):
    a = adapter(projects)
    block = {"type": "tool_use", "id": "dup", "name": "Grep", "input": {"pattern": "foo"}}
    entry = assistant("m", "claude-opus-5-5", (1, 1, 1), content=[block])
    append(transcript(projects), entry, entry)
    d = a.read(SID, NOW)
    assert d.recent_tools.count("Grep: foo") == 1
    assert d.activity == "Grep: foo"


def test_skips_synthetic_sidechain_and_garbage(projects):
    path = transcript(projects)
    with path.open("a") as f:
        f.write("not json\n[1, 2]\n\n")
    append(
        path,
        assistant("s", "<synthetic>", (0, 0, 0)),
        assistant("side", "claude-haiku-5-5", (5, 5, 5), isSidechain=True),
        {"type": "assistant", "message": "not a dict"},
        {"type": "assistant", "message": {"usage": "nope", "content": [1, None]}},
        {"type": "unknown-future-type", "whatever": 1},
    )
    d = adapter(projects).read(SID, NOW)
    assert d.model == "claude-opus-5-5"
    assert d.context.used_tokens == 52936


def test_compact_boundary_replaces_context(projects):
    append(
        transcript(projects),
        {
            "type": "system",
            "subtype": "compact_boundary",
            "compactMetadata": {"preTokens": 52936, "postTokens": 4321},
        },
    )
    assert adapter(projects).read(SID, NOW).context.used_tokens == 4321


def test_notification_in_user_message(projects):
    append(
        transcript(projects),
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": f"<task-notification><task-id>{RUNNING}</task-id>"
                "<tool-use-id>x</tool-use-id><status>stopped</status></task-notification>",
            },
        },
    )
    subs = {s.id: s for s in adapter(projects).read(SID, NOW).subagents}
    assert subs[RUNNING].state == "failed"


def test_rewritten_transcript_starts_over(projects):
    a = adapter(projects)
    a.read(SID, NOW)
    path = transcript(projects)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(assistant("only", "claude-sonnet-5-5", (0, 0, 10))) + "\n")
    tmp.replace(path)
    d = a.read(SID, NOW)
    assert (d.model, d.context.used_tokens, d.title, d.activity) == (
        "claude-sonnet-5-5",
        10,
        None,
        None,
    )


def test_unknown_model_has_no_window(projects):
    append(transcript(projects), assistant("m", "mystery-model", (1, 2, 3)))
    ctx = adapter(projects).read(SID, NOW).context
    assert (ctx.used_tokens, ctx.window_tokens, ctx.percent) == (6, None, None)
    ctx = adapter(projects, windows={"mystery": 1000}).read(SID, NOW).context
    assert ctx.percent == pytest.approx(0.6)


def test_new_and_removed_subagents(projects):
    a = adapter(projects)
    assert len(a.read(SID, NOW).subagents) == 5
    sub_dir = subagent_jsonl(projects, RUNNING).parent
    (sub_dir / "agent-new1.meta.json").write_text(json.dumps({"agentType": "Explore"}))
    assert {s.id for s in a.read(SID, NOW).subagents} >= {"new1"}
    new = next(s for s in a.read(SID, NOW).subagents if s.id == "new1")
    assert (new.name, new.agent_type, new.tokens, new.state) == (
        "Explore",
        "Explore",
        None,
        "unknown",
    )
    shutil.rmtree(sub_dir)
    assert a.read(SID, NOW).subagents == []


def test_missing_and_invalid_sessions(projects):
    a = adapter(projects)
    assert a.read("11111111-0000-4000-8000-000000000000", NOW) is None
    assert a.read("../../etc/passwd", NOW) is None
    assert a.read("*", NOW) is None


def test_session_without_assistant_entries(projects):
    (projects / "-work-project" / "empty.jsonl").write_text('{"type":"user"}\n')
    d = adapter(projects).read("empty", NOW)
    assert (d.model, d.context, d.subagents, d.activity) == (None, None, [], None)


def test_read_never_raises(projects, monkeypatch):
    a = adapter(projects)

    def boom(*args):
        raise RuntimeError("bug")

    monkeypatch.setattr(a, "_read", boom)
    assert a.read(SID, NOW) is None
    assert isinstance(a, Adapter)


def test_forget_drops_state(projects):
    a = adapter(projects)
    a.read(SID, NOW)
    a.forget(SID)
    assert SID not in a._sessions


@pytest.mark.parametrize(
    ("name", "args", "text"),
    [
        ("Bash", {"command": "pytest -q\n  --lf", "description": "x"}, "Bash: pytest -q --lf"),
        ("Read", {"file_path": "/work/project/a.py"}, "Read: a.py"),
        ("Read", {"file_path": "/elsewhere/a.py"}, "Read: /elsewhere/a.py"),
        ("Agent", {"description": "Find files", "prompt": "long"}, "Agent: Find files"),
        ("mcp__x__y", {"n": 1, "q": "hello"}, "mcp__x__y: hello"),
        ("TodoWrite", {"todos": []}, "TodoWrite"),
        ("Bash", "not a dict", "Bash"),
        ("Bash", {"command": "x" * 200}, "Bash: " + "x" * 73 + "…"),
    ],
)
def test_describe_tool(name, args, text):
    assert describe_tool(name, args, "/work/project") == text


def write_cache(projects: Path, age_s: float, **fields) -> Path:
    data = {
        "session_id": SID,
        "model": "claude-opus-5-5",
        "context_window_size": 200_000,
        "used_percentage": 27,
        "tokens": 54_321,
        "ts": int((NOW - timedelta(seconds=age_s)).timestamp()),
    } | fields
    path = projects / "cache" / f"{SID}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data))
    return path


def test_fresh_statusline_cache_gives_exact_context(projects):
    write_cache(projects, age_s=10)
    ctx = adapter(projects).read(SID, NOW).context
    assert (ctx.used_tokens, ctx.window_tokens, ctx.exact) == (54_321, 200_000, True)
    assert ctx.percent == pytest.approx(27.1605)


def test_stale_statusline_cache_falls_back_to_estimate(projects):
    write_cache(projects, age_s=61)
    ctx = adapter(projects).read(SID, NOW).context
    assert (ctx.used_tokens, ctx.window_tokens, ctx.exact) == (52936, 1_000_000, False)


def test_missing_statusline_cache_falls_back_to_estimate(projects):
    ctx = adapter(projects).read(SID, NOW).context
    assert (ctx.used_tokens, ctx.exact) == (52936, False)


def test_cache_follows_the_file_over_time(projects):
    a = adapter(projects)
    write_cache(projects, age_s=0)
    assert a.read(SID, NOW).context.exact is True
    assert a.read(SID, NOW + timedelta(seconds=61)).context.exact is False


@pytest.mark.parametrize(
    "fields",
    [
        {"tokens": None},  # statusline ran before the first API response
        {"context_window_size": None},
        {"context_window_size": 0},
        {"tokens": "54k"},
        {"ts": None},
        {"ts": 10**20},
        {"tokens": True},
    ],
)
def test_incomplete_statusline_cache_is_ignored(projects, fields):
    path = write_cache(projects, age_s=0, **fields)
    assert read_statusline_cache(path, NOW) is None
    assert adapter(projects).read(SID, NOW).context.exact is False


@pytest.mark.parametrize("body", ["", "not json", "[1]", '"x"'])
def test_broken_statusline_cache_is_ignored(projects, body):
    path = write_cache(projects, age_s=0)
    path.write_text(body)
    assert read_statusline_cache(path, NOW) is None
    assert adapter(projects).read(SID, NOW).context.exact is False


# Workflow runs (fixture: one run in progress, see tests/fixtures/README.md)

WF_SID = "00000000-0000-4000-8000-00000000c1f0"
RUN = "wf_60f8bd7b-aac"
RUN_TASK = "w8pqxjttn"
WF_RUNNING = ("a1d86d3122a0ed4ef", "a7414327e90b3dc72")
WF_FAILED = "a1ec5e83b32b8ad50"
RUN_END = FIX.parent / "claude-workflow-end" / f"{RUN}.json"


def run_dir(projects: Path) -> Path:
    return projects / "-work-project" / WF_SID / "subagents" / "workflows" / RUN


def end_run(projects: Path) -> None:
    """What Claude Code writes when the run ends: the run file."""
    dst = projects / "-work-project" / WF_SID / "workflows" / RUN_END.name
    dst.parent.mkdir()
    shutil.copy(RUN_END, dst)


def notify(projects: Path, status: str) -> None:
    note = f"<task-notification><task-id>{RUN_TASK}</task-id><status>{status}</status>"
    append(
        projects / "-work-project" / f"{WF_SID}.jsonl",
        {"type": "queue-operation", "operation": "enqueue", "content": note},
    )


def states(details) -> dict[str, str]:
    return {s.id: s.state for s in details.subagents}


def test_workflow_agents_from_the_fixture(projects):
    d = adapter(projects).read(WF_SID, NOW)
    assert [s.workflow for s in d.subagents] == [RUN] * 7
    assert {s.agent_type for s in d.subagents} == {"workflow-subagent"}
    assert {s.model for s in d.subagents} == {"claude-opus-5-5"}
    assert all(s.tokens and s.started_at for s in d.subagents)
    st = states(d)
    assert sorted(st.values()) == ["done"] * 4 + ["failed"] + ["running"] * 2
    assert [a for a, s in st.items() if s == "running"] == sorted(WF_RUNNING)
    assert st[WF_FAILED] == "failed"
    (run,) = d.workflows
    # The name comes from the Workflow tool result in the parent transcript.
    assert (run.id, run.name, run.state) == (RUN, "example-workflow", "running")
    assert run.started_at == min(s.started_at for s in d.subagents)


def test_stale_workflow_agent_becomes_unknown(projects):
    set_mtime(run_dir(projects) / f"agent-{WF_RUNNING[1]}.jsonl", NOW - timedelta(minutes=31))
    a = adapter(projects)
    st = states(a.read(WF_SID, NOW))
    assert (st[WF_RUNNING[0]], st[WF_RUNNING[1]]) == ("running", "unknown")
    # With nothing written for longer than stale_minutes, the run is unknown too.
    later = a.read(WF_SID, NOW + timedelta(minutes=30))
    assert set(states(later).values()) == {"done", "failed", "unknown"}
    assert later.workflows[0].state == "unknown"


def test_workflow_agent_without_transcript_yet_is_running(projects):
    # The journal says "started" before the agent's transcript exists.
    (run_dir(projects) / f"agent-{WF_RUNNING[1]}.jsonl").unlink()
    d = adapter(projects).read(WF_SID, NOW)
    sub = next(s for s in d.subagents if s.id == WF_RUNNING[1])
    assert (sub.state, sub.tokens, sub.started_at) == ("running", None, None)


def test_workflow_run_file_ends_the_run(projects):
    a = adapter(projects)
    a.read(WF_SID, NOW)
    end_run(projects)
    d = a.read(WF_SID, NOW)
    assert sorted(states(d).values()) == ["done"] * 6 + ["failed"]
    assert states(d)[WF_FAILED] == "failed"  # "error" in the run file
    (run,) = d.workflows
    assert (run.name, run.state) == ("example-workflow", "done")
    assert run.started_at == datetime(2026, 10, 6, 21, 33, 8, 314000, tzinfo=UTC)


def test_ended_run_is_read_from_its_run_file_only(projects):
    end_run(projects)
    a = adapter(projects)
    d = a.read(WF_SID, NOW)
    run = a._sessions[WF_SID].workflows[RUN]
    assert all(f.tail.offset is None for f in run.agents.values())  # transcripts not read
    sub = next(s for s in d.subagents if s.id == WF_RUNNING[0])
    assert (sub.state, sub.tokens, sub.model) == ("done", 9622, "claude-opus-5-5")
    assert sub.started_at == datetime(2026, 10, 6, 21, 33, 8, 372000, tzinfo=UTC)


@pytest.mark.parametrize(
    ("status", "open_agents", "run_state"),
    [("killed", "failed", "failed"), ("completed", "unknown", "done")],
)
def test_task_notification_ends_the_run(projects, status, open_agents, run_state):
    a = adapter(projects)
    a.read(WF_SID, NOW)
    notify(projects, status)
    d = a.read(WF_SID, NOW)
    st = states(d)
    assert [st[x] for x in WF_RUNNING] == [open_agents] * 2
    assert st[WF_FAILED] == "failed"
    assert d.workflows[0].state == run_state


def test_new_workflow_agents_and_runs_are_picked_up(projects):
    a = adapter(projects)
    assert len(a.read(WF_SID, NOW).subagents) == 7
    new = "a0123456789abcdef"
    append(run_dir(projects) / "journal.jsonl", {"type": "started", "agentId": new, "label": "x"})
    append(run_dir(projects) / f"agent-{new}.jsonl", assistant("m1", "claude-haiku-5-5", (1, 2, 3)))
    sub = next(s for s in a.read(WF_SID, NOW).subagents if s.id == new)
    assert (sub.name, sub.state, sub.tokens, sub.model) == ("x", "running", 6, "claude-haiku-5-5")
    # A second run: its folder appears under subagents/workflows/.
    other = run_dir(projects).parent / "wf_00000000-abc"
    other.mkdir()
    append(other / "journal.jsonl", {"type": "launched"}, {"type": "started", "agentId": new})
    d = a.read(WF_SID, NOW)
    assert sorted(w.id for w in d.workflows) == ["wf_00000000-abc", RUN]
    assert next(w for w in d.workflows if w.id != RUN).name == "wf_00000000-abc"  # no name
    assert len(d.subagents) == 9


@pytest.mark.parametrize(
    "run_file", ["", "not json", "[1]", '{"status": "completed", "workflowProgress": 3}']
)
def test_odd_run_files_do_not_break_the_run(projects, run_file):
    path = projects / "-work-project" / WF_SID / "workflows" / f"{RUN}.json"
    path.parent.mkdir()
    path.write_text(run_file)
    d = adapter(projects).read(WF_SID, NOW)
    assert len(d.subagents) == 7
    ended = run_file.startswith("{")
    assert d.workflows[0].state == ("done" if ended else "running")


@pytest.mark.parametrize(
    ("progress", "journal", "run_status", "age_min", "state"),
    [
        ("done", "failed", None, 1, "done"),  # the run file is final
        ("error", None, "completed", 1, "failed"),
        ("killed", None, "completed", 1, "failed"),
        (None, "result", None, 99, "done"),
        (None, "failed", None, 1, "failed"),
        (None, None, "completed", 1, "unknown"),  # the run ended without it
        (None, None, "stopped", 1, "failed"),
        (None, None, None, 29, "running"),
        (None, None, None, 31, "unknown"),
        ("queued", None, None, 1, "running"),  # an unknown run-file state is ignored
    ],
)
def test_workflow_agent_state_rules(progress, journal, run_status, age_min, state):
    written = NOW - timedelta(minutes=age_min)
    got = workflow_agent_state(progress, journal, run_status, written, NOW, timedelta(minutes=30))
    assert got == state
