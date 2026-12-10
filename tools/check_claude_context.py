"""Compare drover's Claude context % with what each live Claude pane's statusline shows.

Development check for PLAN.md "Done when: context % within 2 points of the statusline".
It reads the visible text of each live Claude pane with `herdr pane read` (read-only)
and looks for the private statusline's context segment, e.g. `▓▓░░ 44k 4%` or `225k OVER 22%`.
Only the numbers are printed, never pane text.

Usage: uv run python tools/check_claude_context.py
"""

from __future__ import annotations

import re
import subprocess
import sys

from drover.adapters.claude import ClaudeAdapter
from drover.herdr import snapshot

STATUSLINE = re.compile(r"\[ [^]]* \] [▓░]+ (\d+)k(?: OVER)? (\d+)%")


def statusline_percent(pane_id: str) -> tuple[int, int] | None:
    out = subprocess.run(
        ["herdr", "pane", "read", pane_id, "--source", "visible"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    ).stdout
    found = STATUSLINE.findall(out)
    return (int(found[-1][0]), int(found[-1][1])) if found else None


def main() -> int:
    adapter = ClaudeAdapter()
    rows, worst = [], 0.0
    for agent in snapshot().agents:
        if agent.kind != "claude" or not agent.session_id:
            continue
        shown = statusline_percent(agent.pane_id)
        d = adapter.read(agent.session_id)
        ctx = d.context if d else None
        if shown is None or ctx is None or ctx.percent is None:
            rows.append((agent.pane_id, shown, None, None, None))
            continue
        diff = ctx.percent - shown[1]
        worst = max(worst, abs(diff))
        mark = "exact" if ctx.exact else "est."
        rows.append((agent.pane_id, shown, ctx.used_tokens, f"{ctx.percent:.1f} {mark}", diff))

    print(f"{'PANE':8} {'STATUSLINE':>12} {'DROVER TOKENS':>14} {'DROVER %':>12} {'DIFF':>6}")
    for pane, shown, tokens, pct, diff in rows:
        s = f"{shown[0]}k {shown[1]}%" if shown else "-"
        t = f"{tokens:,}" if tokens is not None else "-"
        d = f"{diff:+.1f}" if diff is not None else "-"
        print(f"{pane:8} {s:>12} {t:>14} {pct or '-':>12} {d:>6}")
    compared = sum(1 for r in rows if r[4] is not None)
    print(
        f"\n{compared} of {len(rows)} Claude agents compared; largest difference {worst:.1f} points"
    )
    return 0 if worst <= 2 else 1


if __name__ == "__main__":
    sys.exit(main())
