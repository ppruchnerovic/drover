"""Short text forms of row values, shared by `drover snapshot` and the UI."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import PurePath

from drover.model import AgentRow, ContextUsage

STATUS_SYMBOLS = {"working": "●", "blocked": "▲", "done": "✓", "idle": "·", "unknown": "?"}
NONE = "—"

_DATE_SUFFIX = re.compile(r"-\d{8}$")
_VERSION_SUFFIX = re.compile(r"-(\d+)-(\d+)$")


def status_symbol(status: str) -> str:
    return STATUS_SYMBOLS.get(status, "?")


def tokens(n: int | None) -> str:
    """812, 38k, 1.2M."""
    if n is None:
        return "?"
    if n < 1000:
        return str(n)
    if n < 1_000_000:
        return f"{n / 1000:.0f}k"
    return f"{n / 1_000_000:.1f}M"


def context(c: ContextUsage | None) -> str:
    """ "~81% 812k/1.0M" (~ = estimated), or just the tokens when the window is unknown."""
    if c is None:
        return NONE
    if c.percent is None:
        return tokens(c.used_tokens)
    mark = "" if c.exact else "~"
    return f"{mark}{c.percent:.0f}% {tokens(c.used_tokens)}/{tokens(c.window_tokens)}"


def duration(d: timedelta) -> str:
    """45s, 4m12, 2h05, 3d04."""
    s = max(0, int(d.total_seconds()))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}"
    if s < 86400:
        return f"{s // 3600}h{s % 3600 // 60:02d}"
    return f"{s // 86400}d{s % 86400 // 3600:02d}"


def status_for(row: AgentRow, now: datetime) -> str:
    """Time in the current status, with ≥ when it was already set at drover's start."""
    if row.status_since is None:
        return "?"
    text = duration(now - row.status_since)
    return f"≥{text}" if row.status_since_at_least else text


def model(name: str | None) -> str:
    """claude-opus-5-5 → opus-5.5, claude-haiku-4-5-20251001 → haiku-4.5."""
    if not name:
        return "?"
    name = _DATE_SUFFIX.sub("", name.removeprefix("claude-"))
    return _VERSION_SUFFIX.sub(r"-\1.\2", name)


def project(row: AgentRow) -> str:
    """The cwd's last folder, plus the branch."""
    name = PurePath(row.cwd).name if row.cwd else "?"
    return f"{name}  {row.branch}" if row.branch else name


def subagents(row: AgentRow) -> str:
    """running/total, or blank without subagents."""
    return f"{row.running_subagents}/{len(row.subagents)}" if row.subagents else ""
