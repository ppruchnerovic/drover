"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from drover import __version__

# `drover statusline` runs on every statusline refresh and must start fast: the modules
# below load asyncio and more, so they are imported where they are used.
if TYPE_CHECKING:
    from drover.collector import Collector
    from drover.herdr import HerdrSnapshot
    from drover.model import AgentRow


def make_collector() -> Collector:
    from drover.collector import Collector

    return Collector()


def format_table(rows: list[AgentRow], now: datetime) -> str:
    """The rows as plain text. LAST is the time since the session file was written (a
    one-shot snapshot has no status times: every status was set before it started)."""
    from drover import fmt

    header = ("ST", "AGENT", "PROJECT / BRANCH", "MODEL", "CONTEXT", "SUB", "LAST", "ACTIVITY")
    table = [header]
    for r in rows:
        table.append(
            (
                fmt.status_symbol(r.status),
                r.kind,
                fmt.project(r),
                fmt.model(r.model) if r.model else fmt.NONE,
                fmt.context(r.context),
                fmt.subagents(r),
                fmt.duration(now - r.updated_at) if r.updated_at else fmt.NONE,
                r.activity or fmt.NONE,
            )
        )
    widths = [max(len(row[i]) for row in table) for i in range(len(header) - 1)]
    lines = [
        "  ".join(c.ljust(w) for c, w in zip(row[:-1], widths, strict=True)) + "  " + row[-1]
        for row in table
    ]
    return "\n".join(line.rstrip() for line in lines)


def snapshot_dict(
    snap: HerdrSnapshot | None, rows: list[AgentRow], now: datetime
) -> dict[str, Any]:
    return {
        "generated_at": now.isoformat(),
        "herdr_version": snap.version if snap else None,
        "protocol": snap.protocol if snap else None,
        "agents": [r.to_dict() for r in rows],
    }


def cmd_snapshot(args: argparse.Namespace) -> int:
    from drover.herdr import HerdrError
    from drover.statusline_cache import prune_statusline_caches

    prune_statusline_caches()
    collector = make_collector()
    now = datetime.now(UTC)
    try:
        rows = collector.refresh(now)
    except HerdrError as exc:
        print(f"drover: {exc}", file=sys.stderr)
        return 1
    if collector.warning:
        print(f"drover: warning: {collector.warning}", file=sys.stderr)
    if args.json:
        json.dump(snapshot_dict(collector.herdr, rows, now), sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(format_table(rows, now))
    return 0


def run_tui(popup: bool = False) -> int:
    # Imported here so that `drover snapshot` does not load Textual.
    from drover.ui.app import run

    return run(popup=popup)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="drover",
        description="Overview of the coding agents running in herdr. "
        "Without a command it starts the TUI.",
    )
    parser.add_argument("--version", action="version", version=f"drover {__version__}")
    parser.add_argument(
        "--popup",
        action="store_true",
        help="for a herdr popup: enter focuses the agent's pane and closes drover, esc closes it",
    )
    sub = parser.add_subparsers(dest="command")
    p_snap = sub.add_parser("snapshot", help="print the current agents once and exit")
    p_snap.add_argument("--json", action="store_true", help="print JSON instead of a table")
    p_snap.set_defaults(func=cmd_snapshot)
    # Only for --help: main() hands `statusline` and `herdr-key` over before parsing.
    sub.add_parser(
        "statusline",
        help="statusline command for Claude Code or Copilot CLI that saves the exact "
        "context for drover (drover statusline -h)",
    )
    sub.add_parser(
        "herdr-key",
        help="bind a herdr key (default prefix+a) to drover in a popup, in herdr's "
        "config.toml (drover herdr-key -h)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["statusline"]:
        from drover.statusline import main as statusline_main

        return statusline_main(argv[1:])
    if argv[:1] == ["herdr-key"]:
        from drover.herdr_key import main as herdr_key_main

        return herdr_key_main(argv[1:])
    args = build_parser().parse_args(argv)
    if args.command is None:
        return run_tui(popup=args.popup)
    try:
        code = args.func(args)
        # Flush here: a pipe closed by `head` otherwise fails in the flush at exit,
        # outside this handler.
        sys.stdout.flush()
        return code
    except BrokenPipeError:
        # Output piped into `head` and the like: stop quietly, without a traceback.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return 0
