"""Compare drover's Copilot context % with what each live Copilot pane's statusline shows.

Development check for PLAN.md "Done when: context % within 2 points of the statusline".
It reads the visible text of each live Copilot pane with `herdr pane read` (read-only)
and looks for the private-copilot-repo statusline's context segment, e.g. `▓▓░░ 50k (5%)` or
`313k OVER (31%)`. It also prints the model and the running/total subagents drover sees.
Only the numbers are printed, never pane text. "exact" rows come from the opt-in
statusline cache (`~/.cache/drover/copilot/`), "est." rows from `events.jsonl`.

Usage: uv run python tools/check_copilot_context.py
"""

from __future__ import annotations

import re
import subprocess
import sys

from drover.adapters.copilot import CopilotAdapter
from drover.herdr import snapshot

STATUSLINE = re.compile(r"\[ [^]]* \] [▓░]+ (\d+)k(?: OVER)? \(?(\d+)%")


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
    adapter = CopilotAdapter()
    rows, worst, worst_exact, exact = [], 0.0, 0.0, 0
    for agent in snapshot().agents:
        if agent.kind != "copilot" or not agent.session_id:
            continue
        shown = statusline_percent(agent.pane_id)
        d = adapter.read(agent.session_id)
        ctx = d.context if d else None
        subs = d.subagents if d else []
        running = sum(1 for s in subs if s.state == "running")
        counts = f"{running}/{len(subs)}"
        model = (d.model if d else None) or "-"
        if shown is None or ctx is None or ctx.percent is None:
            rows.append((agent.pane_id, model, counts, shown, None, None, None))
            continue
        diff = ctx.percent - shown[1]
        worst = max(worst, abs(diff))
        if ctx.exact:
            exact += 1
            worst_exact = max(worst_exact, abs(diff))
        mark = "exact" if ctx.exact else "est."
        pct = f"{ctx.percent:.1f} {mark}"
        rows.append((agent.pane_id, model, counts, shown, ctx.used_tokens, pct, diff))

    print(
        f"{'PANE':8} {'MODEL':18} {'SUB':>5} {'STATUSLINE':>12} {'DROVER TOKENS':>14}"
        f" {'DROVER %':>12} {'DIFF':>6}"
    )
    for pane, model, counts, shown, tokens, pct, diff in rows:
        s = f"{shown[0]}k {shown[1]}%" if shown else "-"
        t = f"{tokens:,}" if tokens is not None else "-"
        d = f"{diff:+.1f}" if diff is not None else "-"
        print(f"{pane:8} {model:18} {counts:>5} {s:>12} {t:>14} {pct or '-':>12} {d:>6}")
    compared = sum(1 for r in rows if r[6] is not None)
    print(
        f"\n{compared} of {len(rows)} Copilot agents compared;"
        f" largest difference {worst:.1f} points"
    )
    print(f"{exact} exact (statusline cache), largest difference {worst_exact:.1f} points")
    return 0 if worst <= 2 else 1


if __name__ == "__main__":
    sys.exit(main())
