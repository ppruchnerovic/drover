"""Render the README screenshot (docs/screenshot.svg) from the test fixtures.

Runs the real DroverApp headless with Textual's pilot over copies of the scrubbed
fixture sessions (tests/fixtures), so the picture holds no real project, branch or
session name. In the copies, the scrubbed folders, branches and `REDACTED` strings are
replaced by made-up ones, so the picture reads like a real session.

Usage: uv run python tools/render_screenshot.py [--out docs/screenshot.svg]
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import cycle
from pathlib import Path

from drover import herdr
from drover.adapters.claude import ClaudeAdapter
from drover.adapters.copilot import CopilotAdapter
from drover.collector import Collector
from drover.config import Config

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures"
NOW = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)
# Made-up folders for the fixture agents, by pane.
PROJECTS = {
    "wBQ:p1": "/work/webshop",
    "wFC:p1": "/work/api-gateway",
    "w6K:p1": "/work/docs-site",
    "w6G:p1": "/work/infra",
    "wGH:p1": "/work/mobile-app",
}

# Made-up folder and branch for each fixture session, replacing /work/project, feature-x.
SESSIONS = {
    "00000000-0000-4000-8000-00000000c1a0": ("/work/webshop", "feat/cart-totals"),
    "00000000-0000-4000-8000-00000000c0b1": ("/work/api-gateway", "fix/rate-limit"),
}
# The Claude fixture session is from October: move it to the minutes before NOW.
CLAUDE_SID = "00000000-0000-4000-8000-00000000c1a0"
CLAUDE_SHIFT = timedelta(days=49, hours=6, minutes=57)
TIMESTAMP = re.compile(r'("timestamp": ?")([^"]+)(")')


def shifted(m: re.Match) -> str:
    try:
        t = datetime.fromisoformat(m[2]) + CLAUDE_SHIFT
    except ValueError:
        return m[0]
    return m[1] + t.isoformat(timespec="milliseconds").replace("+00:00", "Z") + m[3]


# Made-up strings for `REDACTED`, by JSON key.
TEXTS = {
    "command": [
        "uv run pytest -q tests/test_cart.py",
        "git diff --stat",
        "uv run ruff check src",
        "rg -n 'def total' src",
        "uv run pytest -q",
    ],
    "description": [
        "Review the cart totals change",
        "Find callers of Cart.total",
        "Check rounding in the tax rules",
        "Draft the migration notes",
        "Compare with the old price module",
    ],
}
DEFAULT = ["Add VAT rounding to the cart totals", "Tests pass, ready for review"]


def made_up(value, texts: dict[str, Iterator[str]], key: str = ""):
    if isinstance(value, dict):
        return {k: made_up(v, texts, k) for k, v in value.items()}
    if isinstance(value, list):
        return [made_up(v, texts, key) for v in value]
    if value == "REDACTED":
        return next(texts.get(key) or texts[""])
    return value


def rewrite_sessions(root: Path) -> None:
    """Replace the scrubbed strings in the fixture copies under `root`."""
    texts = {k: cycle(v) for k, v in TEXTS.items()} | {"": cycle(DEFAULT)}
    descriptions = cycle(TEXTS["description"])
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        sid = next((s for s in SESSIONS if s in str(path)), None)
        text = path.read_text()
        if path.name.endswith(".meta.json"):  # one subagent each: its own description
            meta = {"description": iter([next(descriptions)]), "": texts[""]}
            text = json.dumps(made_up(json.loads(text), meta), indent=1)
        elif path.suffix == ".json":
            text = json.dumps(made_up(json.loads(text), texts), indent=1)
        elif path.suffix == ".jsonl":
            lines = []
            for line in text.splitlines():
                try:
                    lines.append(json.dumps(made_up(json.loads(line), texts)))
                except ValueError:
                    lines.append(line)
            text = "\n".join(lines) + "\n"
        if sid:
            folder, branch = SESSIONS[sid]
            text = text.replace("/work/project", folder).replace("feature-x", branch)
        if CLAUDE_SID in str(path):
            text = TIMESTAMP.sub(shifted, text)
        path.write_text(text)


def snapshot() -> herdr.HerdrSnapshot:
    snap = herdr.parse_snapshot(json.loads((FIX / "herdr" / "snapshot.json").read_text()))
    agents = [dataclasses.replace(a, cwd=PROJECTS.get(a.pane_id, a.cwd)) for a in snap.agents]
    return dataclasses.replace(snap, agents=agents)


async def render(out: Path, size: tuple[int, int]) -> None:
    # Imported here so XDG_CACHE_HOME is set before drover looks at it.
    from drover.ui.app import DroverApp

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        projects = tmp_path / "projects"
        shutil.copytree(FIX / "claude", projects / "-work-project")
        state = tmp_path / "session-state"
        shutil.copytree(FIX / "copilot", state)
        rewrite_sessions(tmp_path)
        t = (NOW - timedelta(minutes=5)).timestamp()
        for p in tmp_path.rglob("*"):
            os.utime(p, (t, t))
        config = Config(poll_seconds=3600)
        adapters = [
            ClaudeAdapter(projects_dir=projects, config=config, cache_dir=tmp_path / "cc"),
            CopilotAdapter(session_state_dir=state, config=config, cache_dir=tmp_path / "co"),
        ]
        collector = Collector(adapters=adapters, source=snapshot, config=config)
        app = DroverApp(
            collector=collector,
            config=config,
            clock=lambda: NOW,
            focus=lambda _: None,
            events=None,
        )
        async with app.run_test(size=size) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.press("down")  # the working Claude agent, with its subagents
            await pilot.pause()
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(app.export_screenshot(title="drover"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "screenshot.svg")
    parser.add_argument("--width", type=int, default=120)
    parser.add_argument("--height", type=int, default=20)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as cache:
        os.environ["XDG_CACHE_HOME"] = cache  # drover prunes its caches at start
        os.environ["XDG_CONFIG_HOME"] = cache  # the defaults, not the user's config
        asyncio.run(render(args.out, (args.width, args.height)))
    print(args.out)


if __name__ == "__main__":
    main()
