"""`drover statusline <claude|copilot> [-- CMD...]`: the statusline cache writer.

Set as the statusline command of Claude Code or Copilot CLI. Both pipe a JSON payload
to their statusline on every refresh; it holds the exact context numbers, which the
session files lack. This command writes them to
`$XDG_CACHE_HOME/drover/<kind>/<session_id>.json` (default `~/.cache/drover/<kind>/`),
then runs CMD, the user's own statusline, with the same input and passes its output and
exit code through. Without CMD it prints a short line: the model and the context %.

The cache file is one line of JSON: `session_id`, `model` (the model ID),
`context_window_size` and `tokens` (integers, or null when the payload lacks them),
`used_percentage` (a number or null) and `ts` (epoch seconds). It is written to a temp
file (`.<session_id>.<random>`) and renamed, so a reader never sees half a file.
drover reads it in `drover.statusline_cache`.

This runs on every refresh of every agent's statusline, so it imports only the standard
library, and `drover.cli` hands over to it before importing anything else. Problems
with the cache are ignored: drover must never break the statusline.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
import time
from typing import Any, BinaryIO

KINDS = ("claude", "copilot")
# The session IDs the adapters accept; the ID becomes a file name.
SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
MAX_SESSION_ID = 128
CLAUDE_TOKEN_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")

USAGE = "usage: drover statusline {claude,copilot} [-- CMD [ARG...]]"
HELP = f"""{USAGE}

Statusline command for Claude Code (claude) or Copilot CLI (copilot): saves the exact
context numbers from the payload on stdin for drover, then runs CMD, your own
statusline, with the same stdin and passes its output and exit code through. Without
CMD it prints the model and the context %."""


def default_cache_dir(kind: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "drover", kind)


def valid_session_id(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= MAX_SESSION_ID
        and SESSION_ID.match(value) is not None
    )


def _get(obj: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value


def claude_tokens(usage: Any) -> int | None:
    """input + cache_creation + cache_read of `context_window.current_usage`, the same
    formula as `/context`; None before the first API response (usage is null)."""
    if not isinstance(usage, dict):
        return None
    total = 0
    for key in CLAUDE_TOKEN_KEYS:
        value = usage.get(key)
        if value is None:
            continue
        if _int(value) is None:
            return None
        total += value
    return total


def context_numbers(kind: str, payload: dict[str, Any]) -> tuple[Any, Any, Any]:
    """(window, used %, tokens) from a payload. Copilot's `context_window_size` and
    `used_percentage` are session totals, not the window, so it uses other fields."""
    cw = payload.get("context_window")
    if kind == "claude":
        return (
            _get(cw, "context_window_size"),
            _get(cw, "used_percentage"),
            claude_tokens(_get(cw, "current_usage")),
        )
    return (
        _get(cw, "displayed_context_limit"),
        _get(cw, "current_context_used_percentage"),
        _get(cw, "current_context_tokens"),
    )


def cache_record(kind: str, payload: Any, now: float) -> dict[str, Any] | None:
    """The cache file's content, or None when the payload has no valid session ID."""
    if not isinstance(payload, dict) or not valid_session_id(payload.get("session_id")):
        return None
    window, percent, tokens = context_numbers(kind, payload)
    model = _get(payload, "model", "id")
    return {
        "session_id": payload["session_id"],
        "model": model if isinstance(model, str) else None,
        "context_window_size": _int(window),
        "used_percentage": _number(percent),
        "tokens": _int(tokens),
        "ts": int(now),
    }


def write_cache(directory: str, record: dict[str, Any]) -> str:
    """Write `record` to `<directory>/<session_id>.json` atomically; the path."""
    os.makedirs(directory, mode=0o700, exist_ok=True)
    sid = record["session_id"]
    fd, tmp = tempfile.mkstemp(prefix=f".{sid}.", dir=directory)  # mode 0600
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(record, separators=(",", ":")) + "\n")
        path = os.path.join(directory, f"{sid}.json")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return path


def short_line(kind: str, payload: Any) -> str:
    """The line printed without CMD: model name and context %, e.g. `Opus 5.5 · 28%`."""
    if not isinstance(payload, dict):
        return "drover: no statusline input"
    name = _get(payload, "model", "display_name") or _get(payload, "model", "id")
    name = name if isinstance(name, str) else "?"
    percent = _number(context_numbers(kind, payload)[1])
    return name if percent is None else f"{name} · {percent:.0f}%"


def parse_args(argv: list[str]) -> tuple[str, list[str]] | str:
    """(kind, CMD) from the arguments after `statusline`, or an error message. Split at
    `--` by hand: argparse would keep the `--` and take the child's options for ours."""
    if "--" in argv:
        i = argv.index("--")
        own, cmd = argv[:i], argv[i + 1 :]
    else:
        own, cmd = argv, []
    if len(own) != 1 or own[0] not in KINDS:
        return f"{USAGE}\ndrover statusline: expected one of {', '.join(KINDS)} before --"
    return own[0], cmd


def run_command(cmd: list[str], data: bytes | None) -> int:
    """Run CMD with `data` on stdin (None: inherit stdin), stdout and stderr inherited;
    its exit code, 128+N when signal N killed it, or 127/126 when it cannot start."""
    import subprocess  # only needed with CMD

    try:
        proc = subprocess.run(cmd, input=data, check=False)
    except FileNotFoundError:
        print(f"drover statusline: {cmd[0]}: command not found", file=sys.stderr)
        return 127
    except OSError as exc:
        print(f"drover statusline: {cmd[0]}: {exc.strerror or exc}", file=sys.stderr)
        return 126
    return proc.returncode if proc.returncode >= 0 else 128 - proc.returncode


def main(argv: list[str], stdin: BinaryIO | None = None, now: float | None = None) -> int:
    if argv[:1] in (["-h"], ["--help"]):
        print(HELP)
        return 0
    parsed = parse_args(argv)
    if isinstance(parsed, str):
        print(parsed, file=sys.stderr)
        return 2
    kind, cmd = parsed
    stdin = sys.stdin.buffer if stdin is None else stdin

    data: bytes | None = None
    with contextlib.suppress(OSError, ValueError):
        if not stdin.isatty():
            data = stdin.read()
    payload: Any = None
    if data:
        with contextlib.suppress(ValueError):  # also UnicodeDecodeError
            payload = json.loads(data)

    record = cache_record(kind, payload, time.time() if now is None else now)
    if record is not None:
        with contextlib.suppress(Exception):  # never let the cache break the statusline
            write_cache(default_cache_dir(kind), record)

    if cmd:
        sys.stdout.flush()
        return run_command(cmd, data)
    try:
        print(short_line(kind, payload))
        sys.stdout.flush()
    except BrokenPipeError:
        pass
    return 0
