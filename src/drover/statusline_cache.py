"""Exact context from the statusline caches (opt-in, see PLAN.md "Exact context").

The private-claude-repo and private-copilot-repo statuslines receive the exact context numbers from their
agent and, when the user opts in, write them on every refresh to
`$XDG_CACHE_HOME/drover/<kind>/<session_id>.json` (default `~/.cache/drover/<kind>/`):
`session_id`, `model`, `context_window_size`, `used_percentage`, `tokens` and `ts` (epoch
seconds). Both write the same fields; an adapter prefers a fresh file over its estimate.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from drover.model import ContextUsage

CACHE_MAX_AGE = timedelta(seconds=60)


def default_cache_dir(kind: str) -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "drover" / kind


def read_statusline_cache(
    path: Path, now: datetime, max_age: timedelta = CACHE_MAX_AGE
) -> ContextUsage | None:
    """Exact context from a statusline cache file, or None if it is missing, older than
    `max_age` or incomplete (`context_window_size`, `tokens` and `ts` must be integers)."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    window, tokens, ts = data.get("context_window_size"), data.get("tokens"), data.get("ts")
    if not (_is_int(window) and _is_int(tokens) and _is_int(ts) and window > 0 and tokens >= 0):
        return None
    try:
        written = datetime.fromtimestamp(ts, UTC)
    except (OverflowError, OSError, ValueError):
        return None
    if now - written > max_age:
        return None
    return ContextUsage(used_tokens=tokens, window_tokens=window, exact=True)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
