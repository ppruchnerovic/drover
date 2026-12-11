"""Shared code of check_claude_context.py and check_copilot_context.py.

For every live agent of one kind, compare drover's estimate of the context % (the
adapter built with a cache directory that does not exist) with the exact numbers in the
statusline cache file `drover statusline` writes (`~/.cache/drover/<kind>/<sid>.json`,
used while under 60 s old). Only numbers are printed, never pane text.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from drover.herdr import snapshot
from drover.statusline_cache import default_cache_dir, read_statusline_cache

MAX_DIFF = 2.0  # PLAN.md "Done when": context % within 2 points of the statusline


def check(kind: str, adapter_cls: type) -> int:
    estimator = adapter_cls(cache_dir=Path("/nonexistent/drover-check"))
    cache = default_cache_dir(kind)
    now = datetime.now(UTC)
    rows, worst = [], 0.0
    for agent in snapshot().agents:
        if agent.kind != kind or not agent.session_id:
            continue
        exact = read_statusline_cache(cache / f"{agent.session_id}.json", now)
        d = estimator.read(agent.session_id, now)
        est = d.context if d else None
        subs = d.subagents if d else []
        running = sum(1 for s in subs if s.state == "running")
        model = (d.model if d else None) or "-"
        diff = None
        if exact and exact.percent is not None and est and est.percent is not None:
            diff = est.percent - exact.percent
            worst = max(worst, abs(diff))
        rows.append((agent.pane_id, model, f"{running}/{len(subs)}", exact, est, diff))

    print(
        f"{'PANE':8} {'MODEL':18} {'SUB':>5} {'CACHE TOKENS':>13} {'CACHE %':>8}"
        f" {'EST. TOKENS':>12} {'EST. %':>7} {'DIFF':>6}"
    )
    for pane, model, counts, exact, est, diff in rows:
        print(
            f"{pane:8} {model[:18]:18} {counts:>5} {tokens(exact):>13} {percent(exact):>8}"
            f" {tokens(est):>12} {percent(est):>7} {f'{diff:+.1f}' if diff is not None else '-':>6}"
        )
    compared = sum(1 for r in rows if r[5] is not None)
    print(
        f"\n{compared} of {len(rows)} {kind} agents have a fresh cache file;"
        f" largest difference of the estimate {worst:.1f} points"
    )
    return 0 if compared and worst <= MAX_DIFF else 1


def tokens(ctx) -> str:
    return f"{ctx.used_tokens:,}" if ctx else "-"


def percent(ctx) -> str:
    return f"{ctx.percent:.1f}" if ctx and ctx.percent is not None else "-"
