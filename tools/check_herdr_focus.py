"""Check that enter in drover focuses the right herdr pane and that idle agents start
folded.

Development check for PLAN.md "Done when: Enter focuses the right herdr pane; idle agents
are hidden by default". Like tools/check_herdr_events.py it never touches your herdr
session: it starts a headless server for a throwaway named session, creates workspaces
whose panes report as Claude agents (two working, one blocked, two idle), runs the real
`DroverApp` headless against it, and for each non-idle agent focuses an idle pane, presses
enter on the agent and asks herdr which pane is focused afterwards.

Usage: uv run python tools/check_herdr_focus.py [--session drover-test]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time

from check_herdr_events import Server, request, server_up, session_socket, wait_for

from drover.herdr import focus
from drover.ui.app import DroverApp
from drover.ui.table import FOLD_KEY, AgentTable

STATES = ("working", "working", "blocked", "idle", "idle")


def make_agent(path, state: str) -> str:
    result = request(path, "workspace.create", {"label": f"check-{state}", "cwd": "/tmp"})
    pane = result["root_pane"]["pane_id"]
    params = {"pane_id": pane, "source": "drover-check", "agent": "claude", "state": state}
    request(path, "pane.report_agent", params)
    return pane


def focused_pane(path) -> str | None:
    panes = request(path, "pane.list", {})["panes"]
    return next((p["pane_id"] for p in panes if p.get("focused")), None)


async def check(path) -> int:
    panes = {make_agent(path, state): state for state in STATES}
    app = DroverApp()
    failed = False
    async with app.run_test(headless=True, size=(160, 40)) as pilot:
        if await wait_for(pilot, lambda: len(app.rows or []) == len(panes), 10) is None:
            sys.exit("drover did not show the agents")
        await pilot.pause(0.2)
        table = app.query_one(AgentTable)
        idle = {p for p, s in panes.items() if s == "idle"}
        hidden = not idle & set(table.keys) and FOLD_KEY in table.keys
        print(f"idle agents folded at start: {'pass' if hidden else 'FAIL'} ({table.keys})")
        failed |= not hidden

        for pane in [k for k in table.keys if k != FOLD_KEY]:
            # Start from an idle agent's pane, so that a pass cannot be the old focus.
            focus(sorted(idle)[0])
            if focused_pane(path) == pane:
                sys.exit(f"{pane} was already focused")
            table.move_cursor(row=table.keys.index(pane))
            await pilot.pause(0.05)
            start = time.monotonic()
            await pilot.press("enter")
            took = None
            while time.monotonic() - start < 5:
                if focused_pane(path) == pane:
                    took = time.monotonic() - start
                    break
                await pilot.pause(0.02)
            ok = took is not None
            failed |= not ok
            shown = f"{took * 1000:.0f} ms" if ok else f"focused {focused_pane(path)}"
            print(f"  enter on {pane} ({panes[pane]}): {'pass' if ok else 'FAIL'}, {shown}")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--session", default="drover-test", help="throwaway herdr session")
    args = parser.parse_args()
    if args.session == "default":
        sys.exit("refusing to use the default herdr session")
    path = session_socket(args.session)
    if server_up(path):
        sys.exit(f"herdr session {args.session} is already running; stop it first")
    # drover (snapshot, focus and events) talks to the throwaway server only.
    for key in [k for k in os.environ if k.startswith("HERDR_")]:
        del os.environ[key]
    os.environ["HERDR_SOCKET_PATH"] = str(path)

    server = Server(args.session, path)
    server.start()
    try:
        return asyncio.run(check(path))
    finally:
        server.kill()


if __name__ == "__main__":
    sys.exit(main())
