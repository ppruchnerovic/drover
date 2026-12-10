import json
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from drover.adapters.base import Adapter
from drover.adapters.claude import describe_tool
from drover.adapters.copilot import (
    COPILOT_TOOL_KEYS,
    CopilotAdapter,
    read_workspace,
    usage_context,
)
from drover.config import Config

FIX = Path(__file__).parent / "fixtures" / "copilot"
SID = "00000000-0000-4000-8000-00000000c0b1"
NOW = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)
GENERAL = "207faa1f-65fa-4aca-8423-749d64b6a2f8"
EXPLORE = "f2dc7584-5209-408e-b4eb-527e61256925"


@pytest.fixture
def state(tmp_path):
    """A copy of the fixture in a ~/.copilot/session-state layout, files 5 minutes old."""
    shutil.copytree(FIX, tmp_path, dirs_exist_ok=True)
    for p in tmp_path.rglob("*"):
        set_mtime(p, NOW - timedelta(minutes=5))
    return tmp_path


def set_mtime(path: Path, when: datetime) -> None:
    os.utime(path, (when.timestamp(), when.timestamp()))


def events(state: Path) -> Path:
    return state / SID / "events.jsonl"


def append(path: Path, *entries: dict) -> None:
    with path.open("a") as f:
        for e in entries:
            f.write(json.dumps(e) + "\n")


def adapter(state: Path, **config) -> CopilotAdapter:
    return CopilotAdapter(
        session_state_dir=state, config=Config(**config), cache_dir=state / "cache"
    )


def ts(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")


def event(kind: str, data: dict, agent_id: str | None = None, minutes_ago: float = 1) -> dict:
    e = {"type": kind, "data": data, "id": "x", "timestamp": ts(minutes_ago)}
    if agent_id:
        e["agentId"] = agent_id
    return e


def usage(
    model: str, tokens: tuple[int, int, int], agent_id=None, max_prompt=952_000, **kw
) -> dict:
    inp, read, write = tokens
    details = [
        {"tokenType": "input", "tokenCount": inp},
        {"tokenType": "cache_read", "tokenCount": read},
        {"tokenType": "cache_write", "tokenCount": write},
        {"tokenType": "output", "tokenCount": 99},
    ]
    u = {
        "model": model,
        "copilotUsage": {"tokenDetails": details},
        "inputTokens": inp + read + write,
        "maxPromptTokens": max_prompt,
    }
    return event("session.usage_record", {"usage": u}, agent_id, **kw)


def started(agent_id: str, call_id: str, minutes_ago: float = 1, **data) -> dict:
    d = {
        "toolCallId": call_id,
        "agentName": "explore",
        "agentDisplayName": "Explore agent",
        "agentDescription": "Find things",
        "agentType": "explore",
        "model": "claude-haiku-5.5",
        "executionMode": "background",
    } | data
    return event("subagent.started", d, agent_id, minutes_ago)


def expected_context(path: Path) -> int:
    """The context formula applied by hand to the last main-agent usage record."""
    last = None
    for line in path.read_text().splitlines():
        e = json.loads(line)
        if e["type"] == "session.usage_record" and "agentId" not in e:
            last = e["data"]["usage"]["copilotUsage"]["tokenDetails"]
    return sum(d["tokenCount"] for d in last if d["tokenType"] != "output")


def test_main_agent_details(state):
    d = adapter(state).read(SID, NOW)
    assert d.session_id == SID
    assert d.model == "claude-opus-5.5"
    assert d.context.used_tokens == expected_context(events(state)) == 46841
    assert d.context.window_tokens == 1_000_000  # long_context tier: the table window
    assert d.context.exact is False
    assert (d.title, d.cwd, d.branch) == ("Example session", "/work/project", "feature-x")
    assert d.activity == "task_complete: REDACTED"
    assert len(d.recent_tools) == 5
    assert d.recent_tools[-1] == d.activity
    assert d.updated_at == NOW - timedelta(minutes=5)


def test_subagents_from_fixture(state):
    subs = adapter(state).read(SID, NOW).subagents
    assert [s.id for s in subs] == [GENERAL, EXPLORE]  # by start time
    general, explore = subs
    assert (general.agent_type, general.model, general.state) == (
        "general-purpose",
        "claude-sonnet-5.5",
        "done",
    )
    assert (explore.agent_type, explore.model, explore.state) == (
        "explore",
        "claude-haiku-5.5",
        "done",
    )
    assert explore.tokens == 18585  # context of its last call, not the main agent's
    assert explore.name == "REDACTED"
    assert general.name == "REDACTED"  # the task call's description (scrubbed)
    assert general.started_at == datetime(2026, 12, 9, 15, 46, 21, 947000, tzinfo=UTC)


def test_running_stale_and_configurable(state):
    append(events(state), started("new1", "call1", minutes_ago=5))
    subs = {s.id: s for s in adapter(state).read(SID, NOW).subagents}
    assert (subs["new1"].state, subs["new1"].name, subs["new1"].agent_type) == (
        "running",
        "Explore agent",
        "explore",
    )
    later = NOW + timedelta(minutes=30)
    subs = {s.id: s for s in adapter(state).read(SID, later).subagents}
    assert subs["new1"].state == "unknown"
    subs = {s.id: s for s in adapter(state, subagent_stale_minutes=60).read(SID, later).subagents}
    assert subs["new1"].state == "running"


def test_subagent_activity_keeps_it_running(state):
    a = adapter(state)
    append(events(state), started("new1", "call1", minutes_ago=40))
    assert {s.id: s for s in a.read(SID, NOW).subagents}["new1"].state == "unknown"
    append(events(state), usage("claude-haiku-5.5", (1, 2, 3), "new1", minutes_ago=2))
    sub = {s.id: s for s in a.read(SID, NOW).subagents}["new1"]
    assert (sub.state, sub.tokens) == ("running", 6)


def test_subagent_named_by_its_task_call(state):
    task = {"name": "n", "agent_type": "explore", "description": "Find the config"}
    append(
        events(state),
        event(
            "tool.execution_start", {"toolCallId": "call1", "toolName": "task", "arguments": task}
        ),
        started("new1", "call1"),
        started("new2", "call2"),  # a built-in agent without a task call
    )
    subs = {s.id: s for s in adapter(state).read(SID, NOW).subagents}
    assert subs["new1"].name == "Find the config"
    assert subs["new2"].name == "Explore agent"


def test_failed_subagent(state):
    append(
        events(state),
        started("new1", "call1"),
        event(
            "subagent.failed",
            {"toolCallId": "call1", "agentName": "explore", "error": "x", "model": "m"},
            "new1",
        ),
    )
    subs = {s.id: s for s in adapter(state).read(SID, NOW).subagents}
    assert subs["new1"].state == "failed"


def test_end_event_matched_by_tool_call_id(state):
    """Older events have no top-level agentId; the end is matched by toolCallId."""
    start = started("ignored", "call9")
    del start["agentId"]
    append(events(state), start, event("subagent.completed", {"toolCallId": "call9"}))
    subs = {s.id: s for s in adapter(state).read(SID, NOW).subagents}
    assert subs["call9"].state == "done"


def test_follow_up_turn_reopens_a_subagent(state):
    a = adapter(state)
    path = events(state)
    append(path, event("assistant.turn_start", {}, EXPLORE))
    assert {s.id: s for s in a.read(SID, NOW).subagents}[EXPLORE].state == "running"
    append(path, event("assistant.turn_end", {}, EXPLORE))
    assert {s.id: s for s in a.read(SID, NOW).subagents}[EXPLORE].state == "done"


def test_completed_keeps_total_tokens_when_no_usage_seen(state):
    append(
        events(state),
        started("new1", "call1"),
        event("subagent.completed", {"toolCallId": "call1", "totalTokens": 1234}, "new1"),
    )
    sub = {s.id: s for s in adapter(state).read(SID, NOW).subagents}["new1"]
    assert (sub.state, sub.tokens) == ("done", 1234)


def test_shutdown_ends_open_subagents(state):
    append(events(state), started("new1", "call1"), event("session.shutdown", {}))
    subs = {s.id: s for s in adapter(state).read(SID, NOW).subagents}
    assert subs["new1"].state == "unknown"
    assert subs[EXPLORE].state == "done"


def test_subagent_usage_does_not_change_main_context(state):
    append(events(state), usage("claude-haiku-5.5", (1, 1, 1), EXPLORE))
    d = adapter(state).read(SID, NOW)
    assert (d.model, d.context.used_tokens) == ("claude-opus-5.5", 46841)


def test_compaction_replaces_context(state):
    append(
        events(state),
        event(
            "session.compaction_complete",
            {"success": True, "preCompactionTokens": 46841, "postCompactionTokens": 4321},
        ),
    )
    assert adapter(state).read(SID, NOW).context.used_tokens == 4321
    append(events(state), usage("claude-opus-5.5", (1, 2, 3)))
    assert adapter(state).read(SID, NOW).context.used_tokens == 6


@pytest.mark.parametrize(
    ("tier", "model", "max_prompt", "window"),
    [
        ("long_context", "claude-opus-5.5", 952_000, 1_000_000),
        ("long_context", "claude-opus-5.5", 200_000, 1_000_000),  # seen live: shows 1M
        ("default", "claude-opus-5.5", 200_000, 200_000),
        ("long_context", "mystery-model", 922_000, 922_000),
        ("default", "mystery-model", None, 952_000),  # kept from the fixture's last call
    ],
)
def test_window_rules(state, tier, model, max_prompt, window):
    append(
        events(state),
        event("session.model_change", {"newModel": model, "contextTier": tier}),
        usage(model, (1, 2, 3), max_prompt=max_prompt),
    )
    assert adapter(state).read(SID, NOW).context.window_tokens == window


def write_cache(state: Path, age_s: float, session_id: str = SID, **fields) -> Path:
    """A statusline cache file as private-copilot-repo `scripts/statusline.sh` writes it."""
    data = {
        "session_id": session_id,
        "model": "claude-opus-5.5",
        "context_window_size": 1_000_000,
        "used_percentage": 5,
        "tokens": 48_210,
        "ts": int((NOW - timedelta(seconds=age_s)).timestamp()),
    } | fields
    path = state / "cache" / f"{session_id}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data))
    return path


def test_fresh_statusline_cache_gives_exact_context(state):
    write_cache(state, age_s=10, context_window_size=200_000)
    ctx = adapter(state).read(SID, NOW).context
    assert (ctx.used_tokens, ctx.window_tokens, ctx.exact) == (48_210, 200_000, True)
    assert ctx.percent == pytest.approx(24.105)


def test_stale_statusline_cache_falls_back_to_estimate(state):
    write_cache(state, age_s=61)
    ctx = adapter(state).read(SID, NOW).context
    assert (ctx.used_tokens, ctx.window_tokens, ctx.exact) == (46841, 1_000_000, False)


def test_missing_statusline_cache_falls_back_to_estimate(state):
    write_cache(state, age_s=0, session_id="11111111-0000-4000-8000-000000000000")
    ctx = adapter(state).read(SID, NOW).context
    assert (ctx.used_tokens, ctx.exact) == (46841, False)


def test_statusline_cache_follows_the_file_over_time(state):
    a = adapter(state)
    write_cache(state, age_s=0)
    assert a.read(SID, NOW).context.exact is True
    assert a.read(SID, NOW + timedelta(seconds=61)).context.exact is False
    write_cache(state, age_s=-61, tokens=50_000)
    assert a.read(SID, NOW + timedelta(seconds=61)).context.used_tokens == 50_000


def test_statusline_cache_before_the_first_usage_record(state):
    """A new session: the statusline already knows the window, events have no usage yet."""
    lines = events(state).read_text().splitlines(keepends=True)
    events(state).write_text("".join(x for x in lines if "session.usage_record" not in x))
    assert adapter(state).read(SID, NOW).context is None
    write_cache(state, age_s=0, tokens=0)
    ctx = adapter(state).read(SID, NOW).context
    assert (ctx.used_tokens, ctx.window_tokens, ctx.exact) == (0, 1_000_000, True)


@pytest.mark.parametrize(
    "fields",
    [
        {"tokens": None},  # payload without current_context_tokens
        {"context_window_size": None},  # payload without displayed_context_limit
        {"context_window_size": 0},
        {"tokens": 48.2},
        {"ts": "now"},
    ],
)
def test_incomplete_statusline_cache_is_ignored(state, fields):
    write_cache(state, age_s=0, **fields)
    ctx = adapter(state).read(SID, NOW).context
    assert (ctx.used_tokens, ctx.exact) == (46841, False)


@pytest.mark.parametrize("body", ["", "{", "not json", "[1]", "null"])
def test_broken_statusline_cache_is_ignored(state, body):
    write_cache(state, age_s=0).write_text(body)
    ctx = adapter(state).read(SID, NOW).context
    assert (ctx.used_tokens, ctx.exact) == (46841, False)


def test_model_change_and_fallback_model(state):
    path = events(state)
    a = adapter(state)
    append(path, event("session.model_change", {"newModel": "gpt-6.1-sol"}))
    assert a.read(SID, NOW).model == "gpt-6.1-sol"
    append(path, usage("claude-opus-4.8", (1, 1, 1)))  # the model that actually answered
    assert a.read(SID, NOW).model == "claude-opus-4.8"
    # a subagent's model change is not the session's
    append(path, event("session.model_change", {"newModel": "claude-haiku-5.5"}, EXPLORE))
    assert a.read(SID, NOW).model == "claude-opus-4.8"


def test_context_changed_updates_branch_and_cwd(state):
    append(
        events(state),
        event("session.context_changed", {"cwd": "/work/other", "branch": "feature-y"}),
    )
    d = adapter(state).read(SID, NOW)
    assert (d.cwd, d.branch, d.title) == ("/work/other", "feature-y", "Example session")


def test_incremental_updates(state):
    a = adapter(state)
    path = events(state)
    a.read(SID, NOW)
    offset = a._sessions[SID].tail.offset
    append(
        path,
        event(
            "tool.execution_start",
            {"toolCallId": "t1", "toolName": "view", "arguments": {"path": "/work/project/a.py"}},
        ),
        event("tool.execution_start", {"toolCallId": "t2", "toolName": "grep"}, EXPLORE),
    )
    d = a.read(SID, NOW)
    assert a._sessions[SID].tail.offset > offset
    assert d.activity == "view: a.py"  # the subagent's grep is not the main activity

    line = json.dumps(usage("claude-opus-5.5", (0, 0, 7)))
    with path.open("a") as f:
        f.write(line[:30])
    assert a.read(SID, NOW).context.used_tokens == 46841
    with path.open("a") as f:
        f.write(line[30:] + "\n")
    assert a.read(SID, NOW).context.used_tokens == 7


def test_same_tool_call_counted_once(state):
    e = event("tool.execution_start", {"toolCallId": "dup", "toolName": "bash"})
    append(events(state), e, e)
    assert adapter(state).read(SID, NOW).recent_tools.count("bash") == 1


def test_head_scan_finds_early_subagents_and_context(state):
    """A tail-only first read of a big file still lists subagents started before it."""
    path = events(state)
    filler = [event("hook.start", {"n": i}) for i in range(200)]
    append(path, *filler, usage("claude-opus-5.5", (1, 2, 3)))
    a = CopilotAdapter(
        session_state_dir=state, config=Config(), first_read_bytes=2000, cache_dir=state / "cache"
    )
    d = a.read(SID, NOW)
    assert a._sessions[SID].tail.partial_start
    assert {s.id for s in d.subagents} == {GENERAL, EXPLORE}
    assert all(s.state == "done" for s in d.subagents)
    assert d.branch == "feature-x"
    assert d.context.window_tokens == 1_000_000  # tier from session.start in the head
    # The head is scanned once; later reads only see what is appended.
    append(path, started("new1", "call1"))
    assert len(a.read(SID, NOW).subagents) == 3


def test_skips_garbage(state):
    with events(state).open("a") as f:
        f.write('not json\n[1]\n\n{"type": 5}\n{"type":"session.usage_record","data":[]}\n')
    append(
        events(state),
        event("session.usage_record", {"usage": "nope"}),
        event("session.usage_record", {"usage": {"copilotUsage": {"tokenDetails": [1, None]}}}),
        event("subagent.completed", {"toolCallId": "unknown-call"}, "unknown-agent"),
        event("tool.execution_start", {"toolName": None}),
        event("some.future_event", {"whatever": 1}),
    )
    d = adapter(state).read(SID, NOW)
    assert (d.model, d.context.used_tokens, len(d.subagents)) == ("claude-opus-5.5", 46841, 2)


def test_rewritten_file_starts_over(state):
    a = adapter(state)
    a.read(SID, NOW)
    path = events(state)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(usage("claude-sonnet-5.5", (0, 0, 10))) + "\n")
    tmp.replace(path)
    d = a.read(SID, NOW)
    assert (d.model, d.context.used_tokens, d.subagents, d.activity) == (
        "claude-sonnet-5.5",
        10,
        [],
        None,
    )


def test_workspace_yaml_missing_or_changed(state):
    ws = state / SID / "workspace.yaml"
    a = adapter(state)
    assert a.read(SID, NOW).title == "Example session"
    ws.write_text("name: 'It''s: renamed'\nbranch: other\n")
    set_mtime(ws, NOW)
    d = a.read(SID, NOW)
    assert d.title == "It's: renamed"
    assert d.branch == "feature-x"  # the events' branch wins over workspace.yaml
    ws.unlink()
    assert a.read(SID, NOW).title is None


def test_workspace_only_session(state):
    """No context in the events (or not read yet): cwd and branch from workspace.yaml."""
    (state / "s2").mkdir()
    first = usage("mystery", (1, 1, 1), max_prompt=None)
    (state / "s2" / "events.jsonl").write_text(json.dumps(first) + "\n")
    (state / "s2" / "workspace.yaml").write_text("cwd: /work/two\nbranch: main\nname: Two\n")
    d = adapter(state).read("s2", NOW)
    assert (d.cwd, d.branch, d.title) == ("/work/two", "main", "Two")
    assert (d.context.used_tokens, d.context.window_tokens, d.context.percent) == (3, None, None)


@pytest.mark.parametrize(
    ("text", "parsed"),
    [
        ("a: b\nc: 'd: e'\n", {"a": "b", "c": "d: e"}),
        ('name: "say \\"hi\\""\n', {"name": 'say "hi"'}),
        ("list:\n  - x\n# comment\nk: v\n", {"list": "", "k": "v"}),
        ('bad: "unterminated\n', {}),
    ],
)
def test_read_workspace(tmp_path, text, parsed):
    path = tmp_path / "workspace.yaml"
    path.write_text(text)
    assert read_workspace(path) == parsed
    assert read_workspace(tmp_path / "missing.yaml") == {}


def test_usage_context_falls_back_to_input_tokens():
    assert usage_context({"inputTokens": 42}) == 42
    assert usage_context({"copilotUsage": {"tokenDetails": []}, "inputTokens": 7}) == 7
    assert usage_context("x") is None
    assert usage_context({}) is None


@pytest.mark.parametrize(
    ("name", "args", "text"),
    [
        ("bash", {"command": "pytest -q", "description": "x"}, "bash: pytest -q"),
        ("view", {"path": "/work/project/src/a.py"}, "view: src/a.py"),
        ("edit", {"path": "/elsewhere/a.py", "old_str": "x"}, "edit: /elsewhere/a.py"),
        ("task", {"name": "n", "description": "Find files", "prompt": "p"}, "task: Find files"),
        ("report_intent", {"intent": "Exploring"}, "report_intent: Exploring"),
        ("jira-get_issue", {"issue_key": "ABC-1"}, "jira-get_issue: ABC-1"),
    ],
)
def test_describe_copilot_tools(name, args, text):
    assert describe_tool(name, args, "/work/project", COPILOT_TOOL_KEYS) == text


def test_missing_and_invalid_sessions(state):
    a = adapter(state)
    assert a.read("11111111-0000-4000-8000-000000000000", NOW) is None
    assert a.read("../etc", NOW) is None
    assert a.read("*", NOW) is None


def test_read_never_raises(state, monkeypatch):
    a = adapter(state)

    def boom(*args):
        raise RuntimeError("bug")

    monkeypatch.setattr(a, "_read", boom)
    assert a.read(SID, NOW) is None
    assert isinstance(a, Adapter)


def test_forget_and_vanished_session(state):
    a = adapter(state)
    a.read(SID, NOW)
    a.forget(SID)
    assert SID not in a._sessions
    a.read(SID, NOW)
    shutil.rmtree(state / SID)
    assert a.read(SID, NOW) is None
    assert SID not in a._sessions
