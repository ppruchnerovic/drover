"""Measure how fast a herdr status change reaches drover's UI, and check that drover
survives a herdr server restart.

Development check for PLAN.md "Done when: a status change shows up within 2 s (events)"
and bead drover-yjc.7. It never touches your herdr session: it starts its own headless
server for a throwaway named session (`herdr --session <name> server`), points drover at
that socket, and makes a pane look like a Claude agent with `pane.report_agent` (what
agent integrations call). It then runs the real `DroverApp` headless and times each
status change from the report until the app's rows show it.

With `--restart` it then kills the server (SIGKILL), checks that the app keeps running
and shows the error, starts the server again and times status changes once more.
`--poll-only` runs the same without the event subscription, for comparison.

Usage: uv run python tools/check_herdr_events.py [--session drover-test] [--rounds 10]
       [--restart] [--poll-only]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import signal
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

from drover.config import Config, load_config
from drover.ui.app import DroverApp

STATES = ("blocked", "working")


def session_socket(name: str) -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "herdr" / "sessions" / name / "herdr.sock"


def request(path: Path, method: str, params: dict) -> dict:
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(5)
        s.connect(str(path))
        s.sendall(json.dumps({"id": "check", "method": method, "params": params}).encode())
        s.sendall(b"\n")
        response = json.loads(s.makefile("rb").readline())
    if "error" in response:
        raise RuntimeError(f"{method}: {response['error']}")
    return response["result"]


def server_up(path: Path) -> bool:
    try:
        request(path, "ping", {})
    except (OSError, ValueError, RuntimeError):
        return False
    return True


class Server:
    """A headless herdr server for the throwaway session, owned by this script."""

    def __init__(self, name: str, path: Path, env: dict[str, str] | None = None):
        self.name, self.path = name, path
        self.env = env or {}  # added to the environment, e.g. HERDR_CONFIG_PATH
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("HERDR_")}
        env.update(self.env)
        self.proc = subprocess.Popen(
            ["herdr", "--session", self.name, "server"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        deadline = time.monotonic() + 10
        while not server_up(self.path):
            if time.monotonic() > deadline:
                sys.exit("the throwaway herdr server did not start")
            time.sleep(0.05)

    def kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait()


def make_agent(path: Path) -> str:
    """A new workspace whose pane herdr then lists as a Claude agent."""
    result = request(path, "workspace.create", {"label": "drover-check", "cwd": "/tmp"})
    pane = result["root_pane"]["pane_id"]
    report(path, pane, "working")
    return pane


def report(path: Path, pane: str, state: str) -> None:
    params = {"pane_id": pane, "source": "drover-check", "agent": "claude", "state": state}
    request(path, "pane.report_agent", params)


async def wait_for(pilot, predicate, timeout: float) -> float | None:
    """Seconds until `predicate()` holds, or None after `timeout`."""
    start = time.monotonic()
    while not predicate():
        if time.monotonic() - start > timeout:
            return None
        await pilot.pause(0.005)
    return time.monotonic() - start


def status_of(app: DroverApp, pane: str) -> str | None:
    return next((r.status for r in app.rows or [] if r.pane_id == pane), None)


async def toggle(pilot, app: DroverApp, path: Path, pane: str, rounds: int) -> list[float]:
    latencies = []
    for i in range(rounds):
        # A random pause so that the changes do not line up with the poll.
        await pilot.pause(random.uniform(0.3, 2.0))
        state = STATES[i % 2] if status_of(app, pane) != STATES[i % 2] else STATES[(i + 1) % 2]
        start = time.monotonic()
        report(path, pane, state)
        took = await wait_for(pilot, lambda s=state: status_of(app, pane) == s, timeout=15)
        if took is None:
            print(f"  {state:8} not shown after 15 s")
            continue
        latencies.append(time.monotonic() - start)
        print(f"  {state:8} shown after {latencies[-1] * 1000:6.0f} ms")
    return latencies


def summary(label: str, latencies: list[float], rounds: int) -> None:
    if not latencies:
        print(f"{label}: none of {rounds} changes shown")
        return
    ms = sorted(x * 1000 for x in latencies)
    print(
        f"{label}: {len(ms)}/{rounds} shown; min {ms[0]:.0f} ms, median "
        f"{statistics.median(ms):.0f} ms, max {ms[-1]:.0f} ms"
    )


async def check(args: argparse.Namespace, server: Server) -> int:
    path = server.path
    config = Config(**{**load_config().__dict__, "poll_seconds": 5.0})
    app = DroverApp(config=config, **({"events": None} if args.poll_only else {}))
    failed = False
    async with app.run_test(headless=True, size=(160, 40)) as pilot:
        pane = make_agent(path)
        if await wait_for(pilot, lambda: status_of(app, pane) is not None, 10) is None:
            sys.exit("drover did not show the agent")
        if not args.poll_only and await wait_for(pilot, lambda: app.events_live, 10) is None:
            sys.exit("drover did not subscribe to the events")
        mode = "poll only" if args.poll_only else "events"
        print(f"status changes ({mode}, poll every {config.poll_seconds:g} s):")
        before = await toggle(pilot, app, path, pane, args.rounds)
        summary("before", before, args.rounds)
        failed |= len(before) < args.rounds

        if args.restart:
            print("killing the herdr server")
            server.kill()
            took = await wait_for(pilot, lambda: app.error is not None and not app.events_live, 10)
            print(
                f"  drover running: {app.is_running}; error shown after "
                f"{'-' if took is None else f'{took * 1000:.0f} ms'}: {app.error}"
            )
            failed |= took is None or not app.is_running
            await pilot.pause(2)
            print("starting it again")
            server.start()
            pane = make_agent(path)
            took = await wait_for(
                pilot,
                lambda: (
                    status_of(app, pane) is not None
                    and app.error is None
                    and (args.poll_only or app.events_live)
                ),
                15,
            )
            print(
                f"  agent shown and events back after "
                f"{'-' if took is None else f'{took * 1000:.0f} ms'}"
            )
            failed |= took is None
            after = await toggle(pilot, app, path, pane, args.rounds)
            summary("after restart", after, args.rounds)
            failed |= len(after) < args.rounds
        failed |= not app.is_running
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--session", default="drover-test", help="throwaway herdr session")
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--restart", action="store_true", help="kill and restart herdr")
    parser.add_argument("--poll-only", action="store_true", help="no event subscription")
    args = parser.parse_args()
    if args.session == "default":
        sys.exit("refusing to use the default herdr session")

    path = session_socket(args.session)
    if server_up(path):
        sys.exit(f"herdr session {args.session} is already running; stop it first")
    # drover (snapshot subprocess and event socket) talks to the throwaway server only.
    for key in [k for k in os.environ if k.startswith("HERDR_")]:
        del os.environ[key]
    os.environ["HERDR_SOCKET_PATH"] = str(path)

    server = Server(args.session, path)
    server.start()
    try:
        return asyncio.run(check(args, server))
    finally:
        server.kill()


if __name__ == "__main__":
    sys.exit(main())
