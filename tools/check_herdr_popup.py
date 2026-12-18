"""Check the herdr key that opens drover in a popup, from the key press to the focused
pane.

Development check for PLAN.md "Packaging and herdr plugin" (the popup). Like the other
herdr checks it never touches your herdr session or your herdr config: it writes a
config with `drover herdr-key`'s block to a temporary file (`HERDR_CONFIG_PATH`), starts
a headless server for a throwaway named session with it, and creates one blocked and two
idle Claude agents. Then it attaches a real herdr client in a pseudo-terminal and types
into it:

1. the key (prefix, then `a`): the plugin's `drover: open in popup` action must start
   `drover --popup`;
2. enter: herdr must focus the blocked agent's pane (an idle one was focused before),
   drover must exit and the popup must be gone;
3. the key again and esc: the popup must close and the focus must stay.

It uses the drover plugin that herdr has installed and the `drover` on your PATH, so link
both from the checkout first (README "Development"). `--save-screen PATH` writes what
the client drew while the popup was open (raw terminal output for a 160x45 terminal).

Usage: uv run python tools/check_herdr_popup.py [--session drover-test]
       [--save-screen PATH]
"""

from __future__ import annotations

import argparse
import fcntl
import os
import pty
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
from datetime import datetime
from pathlib import Path

from check_herdr_events import Server, request, server_up, session_socket

from drover import herdr_key

KEY = herdr_key.DEFAULT_KEY
PREFIX = b"\x02"  # herdr's default prefix, ctrl+b
COLS, ROWS = 160, 45


class Client:
    """A herdr client attached to the session in a pseudo-terminal."""

    def __init__(self, session: str, env: dict[str, str]):
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
        self.proc = subprocess.Popen(
            ["herdr", "--session", session],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env={**env, "TERM": "xterm-256color"},
            start_new_session=True,
            preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),
        )
        os.close(slave)
        self.output = bytearray()
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self) -> None:
        while True:
            try:
                data = os.read(self.master, 65536)
            except OSError:
                return
            if not data:
                return
            self.output += data

    def type(self, data: bytes) -> None:
        os.write(self.master, data)

    def wait_until_drawn(self, timeout: float = 10) -> bool:
        """True once the client has drawn something and then been quiet for 0.5 s."""
        deadline, seen, quiet_since = time.monotonic() + timeout, 0, time.monotonic()
        while time.monotonic() < deadline:
            if len(self.output) != seen:
                seen, quiet_since = len(self.output), time.monotonic()
            elif seen and time.monotonic() - quiet_since > 0.5:
                return True
            time.sleep(0.05)
        return False

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait()
        os.close(self.master)


def make_agent(path: Path, state: str) -> str:
    result = request(path, "workspace.create", {"label": f"check-{state}", "cwd": "/tmp"})
    pane = result["root_pane"]["pane_id"]
    params = {"pane_id": pane, "source": "drover-check", "agent": "claude", "state": state}
    request(path, "pane.report_agent", params)
    return pane


def focused_pane(path: Path) -> str | None:
    panes = request(path, "pane.list", {})["panes"]
    return next((p["pane_id"] for p in panes if p.get("focused")), None)


def popup_drovers(server_pid: int) -> list[int]:
    """The `drover --popup` processes below the server."""
    out = subprocess.run(
        ["ps", "-e", "-o", "pid=,ppid=,args="], capture_output=True, text=True, check=True
    ).stdout
    rows = [line.split(None, 2) for line in out.splitlines()]
    below, found = {str(server_pid)}, []
    for _ in range(8):  # server -> sh -c -> drover, with room to spare
        for pid, ppid, args in (r for r in rows if len(r) == 3):
            if ppid in below and pid not in below:
                below.add(pid)
                if "--popup" in args.split() and not args.startswith("sh "):
                    found.append(int(pid))
    return found


def popup_gone(path: Path) -> bool:
    """Whether herdr has no popup open (if it has one, this closes it)."""
    try:
        request(path, "popup.close", {})
    except RuntimeError as exc:
        return "popup_not_open" in str(exc)
    return False


def wait(predicate, timeout: float) -> float | None:
    start = time.monotonic()
    while not predicate():
        if time.monotonic() - start > timeout:
            return None
        time.sleep(0.02)
    return time.monotonic() - start


def result(label: str, ok: bool, detail: str = "") -> bool:
    print(f"{label}: {'pass' if ok else 'FAIL'}{', ' + detail if detail else ''}")
    return ok


def check(path: Path, server: Server, client: Client, screen: Path | None) -> int:
    blocked = make_agent(path, "blocked")
    idle = [make_agent(path, "idle"), make_agent(path, "idle")]
    assert server.proc is not None
    pid = server.proc.pid
    if not client.wait_until_drawn():
        sys.exit("the herdr client did not draw anything")
    ok = True

    # Start from an idle agent's pane, so that a pass cannot be the old focus.
    request(path, "pane.focus", {"pane_id": idle[0]})
    client.type(PREFIX + b"a")
    took = wait(lambda: popup_drovers(pid), 10)
    ok &= result(f"{KEY} opens drover --popup", took is not None, f"{(took or 0) * 1000:.0f} ms")
    if took is None:
        return 1
    time.sleep(2)  # drover reads the agents
    if screen is not None:
        screen.write_bytes(bytes(client.output))
    # Enter until drover takes it: the table is empty until the first rows are in.
    start = time.monotonic()
    while popup_drovers(pid) and time.monotonic() - start < 10:
        client.type(b"\r")
        time.sleep(0.3)
    ok &= result("enter closes drover", not popup_drovers(pid))
    now = wait(lambda: focused_pane(path) == blocked, 2)
    ok &= result("enter focused the agent's pane", now is not None, f"focused {focused_pane(path)}")
    ok &= result("the popup is gone", popup_gone(path))

    client.type(PREFIX + b"a")
    ok &= result(f"{KEY} opens it again", wait(lambda: popup_drovers(pid), 10) is not None)
    time.sleep(2)  # until drover reads keys
    client.type(b"\x1b")
    closed = wait(lambda: not popup_drovers(pid), 5)
    ok &= result("esc closes drover", closed is not None)
    ok &= result("the popup is gone", popup_gone(path))
    ok &= result("esc left the focus alone", focused_pane(path) == blocked)
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--session", default="drover-test", help="throwaway herdr session")
    parser.add_argument("--save-screen", type=Path, help="write the client's output here")
    args = parser.parse_args()
    if args.session == "default":
        sys.exit("refusing to use the default herdr session")
    path = session_socket(args.session)
    if server_up(path):
        sys.exit(f"herdr session {args.session} is already running; stop it first")

    with tempfile.TemporaryDirectory(prefix="drover-check-") as tmp:
        config = Path(tmp) / "config.toml"
        # Without onboarding: its screen would take the key.
        text = herdr_key.with_key("onboarding = false\n", KEY).text
        herdr_key.write(config, text, datetime.now())
        env = {k: v for k, v in os.environ.items() if not k.startswith("HERDR_")}
        env["HERDR_CONFIG_PATH"] = str(config)
        # Everything below talks to the throwaway server only.
        os.environ.clear()
        os.environ.update(env, HERDR_SOCKET_PATH=str(path))

        server = Server(args.session, path, {"HERDR_CONFIG_PATH": str(config)})
        server.start()
        client = None
        try:
            if herdr_key.popup_action_installed() is not True:
                sys.exit("herdr has no drover popup action: herdr plugin link <checkout>")
            client = Client(args.session, env)
            return check(path, server, client, args.save_screen)
        finally:
            if client is not None:
                client.close()
            server.kill()


if __name__ == "__main__":
    sys.exit(main())
