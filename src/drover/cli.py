"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import sys

from drover import __version__
from drover.herdr import HerdrError, HerdrSnapshot, snapshot


def format_table(snap: HerdrSnapshot) -> str:
    rows = [("STATUS", "AGENT", "WORKSPACE", "PANE", "TITLE")]
    rows += [(a.status, a.kind, a.workspace, a.pane_id, a.title) for a in snap.agents]
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]) - 1)]
    lines = [
        "  ".join(c.ljust(w) for c, w in zip(r[:-1], widths, strict=True)) + "  " + r[-1]
        for r in rows
    ]
    return "\n".join(line.rstrip() for line in lines)


def cmd_snapshot(args: argparse.Namespace) -> int:
    try:
        snap = snapshot()
    except HerdrError as exc:
        print(f"drover: {exc}", file=sys.stderr)
        return 1
    if args.json:
        json.dump(snap.to_dict(), sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(format_table(snap))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="drover", description="Overview of the coding agents running in herdr."
    )
    parser.add_argument("--version", action="version", version=f"drover {__version__}")
    sub = parser.add_subparsers(dest="command")
    p_snap = sub.add_parser("snapshot", help="print the current agents once and exit")
    p_snap.add_argument("--json", action="store_true", help="print JSON instead of a table")
    p_snap.set_defaults(func=cmd_snapshot)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command is None:
        print("drover: TUI not built yet; try `drover snapshot`", file=sys.stderr)
        return 0
    return args.func(args)
