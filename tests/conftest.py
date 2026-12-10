"""Shared fixtures: the real adapters over copies of the session fixtures."""

import dataclasses
import json
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from drover import herdr
from drover.adapters.base import Adapter
from drover.adapters.claude import ClaudeAdapter
from drover.adapters.copilot import CopilotAdapter
from drover.config import Config

FIX = Path(__file__).parent / "fixtures"
CLAUDE_SID = "00000000-0000-4000-8000-00000000c1a0"
COPILOT_SID = "00000000-0000-4000-8000-00000000c0b1"
CLAUDE_WF_SID = "00000000-0000-4000-8000-00000000c1f0"  # a session with a workflow run
NOW = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)
CONFIG = Config()


@pytest.fixture(autouse=True)
def isolated_cache_home(tmp_path_factory, monkeypatch) -> Path:
    """`$XDG_CACHE_HOME` in a tmp dir: `drover snapshot` and the TUI prune the statusline
    caches when they start, and a test must never touch the real ones."""
    cache = tmp_path_factory.mktemp("cache-home")
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    return cache


def fixture_snapshot() -> herdr.HerdrSnapshot:
    return herdr.parse_snapshot(json.loads((FIX / "herdr" / "snapshot.json").read_text()))


def with_workflow_agent(snap: herdr.HerdrSnapshot, pane_id: str) -> herdr.HerdrSnapshot:
    """The snapshot with `pane_id` working in the fixture session that runs a workflow."""
    agents = [
        dataclasses.replace(a, session_id=CLAUDE_WF_SID, status="working")
        if a.pane_id == pane_id
        else a
        for a in snap.agents
    ]
    return dataclasses.replace(snap, agents=agents)


@pytest.fixture
def adapters(tmp_path) -> list[Adapter]:
    """The real adapters over copies of the session fixtures, all files 5 minutes old."""
    projects = tmp_path / "projects"
    shutil.copytree(FIX / "claude", projects / "-work-project")
    state = tmp_path / "session-state"
    shutil.copytree(FIX / "copilot", state)
    for p in tmp_path.rglob("*"):
        t = (NOW - timedelta(minutes=5)).timestamp()
        os.utime(p, (t, t))
    return [
        ClaudeAdapter(projects_dir=projects, config=CONFIG, cache_dir=tmp_path / "claude-cache"),
        CopilotAdapter(
            session_state_dir=state, config=CONFIG, cache_dir=tmp_path / "copilot-cache"
        ),
    ]
