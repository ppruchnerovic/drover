"""Exact context from the statusline caches (opt-in, see PLAN.md "Exact context").

The private-claude-repo and private-copilot-repo statuslines receive the exact context numbers from their
agent and, when the user opts in, write them on every refresh to
`$XDG_CACHE_HOME/drover/<kind>/<session_id>.json` (default `~/.cache/drover/<kind>/`):
`session_id`, `model`, `context_window_size`, `used_percentage`, `tokens` and `ts` (epoch
seconds). Both write the same fields; an adapter prefers a fresh file over its estimate.

Nothing in the statuslines deletes these files (one per session, ~160 bytes), and they
must stay fast, so drover prunes them when it starts (`prune_statusline_caches`).
"""

from __future__ import annotations

import json
import logging
import os
import stat
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from drover.model import ContextUsage

log = logging.getLogger(__name__)

CACHE_MAX_AGE = timedelta(seconds=60)
# Cache files older than this are deleted at startup. A file is only used while it is
# under a minute old, and a live statusline rewrites it every 15 s.
PRUNE_AFTER = timedelta(days=7)
CACHE_KINDS = ("claude", "copilot")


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


def prune_statusline_caches(
    now: float | None = None, max_age: timedelta = PRUNE_AFTER
) -> dict[str, int]:
    """Prune the cache directories of all statusline kinds; the number of files deleted
    per kind. Never raises: drover must start whatever state the cache is in."""
    now = time.time() if now is None else now
    removed: dict[str, int] = {}
    for kind in CACHE_KINDS:
        try:
            removed[kind] = prune_statusline_cache(default_cache_dir(kind), now, max_age)
        except Exception:  # housekeeping: never worth a crash
            log.warning("pruning the %s statusline cache failed", kind, exc_info=True)
            removed[kind] = 0
    return removed


def prune_statusline_cache(directory: Path, now: float, max_age: timedelta = PRUNE_AFTER) -> int:
    """Delete the cache files in `directory` (not below it) whose mtime is more than
    `max_age` before `now` (epoch seconds); the number deleted.

    Only regular files named `<session_id>.json` qualify: no directories, symlinks, other
    names, or the statuslines' temp files (`.<session_id>.<suffix>`). A file that is being
    written is safe: the statuslines write a temp file and rename it over the `.json`, so
    a `.json` that is replaced after its age was checked is new and its stat is fresh. A
    missing directory (not opted in) deletes nothing; other errors are logged once per
    directory and skipped.
    """
    cutoff = now - max_age.total_seconds()
    removed = 0
    failed: list[OSError] = []
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                name = entry.name
                if name.startswith(".") or not name.endswith(".json"):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)  # an lstat, made now
                    if not stat.S_ISREG(st.st_mode) or st.st_mtime >= cutoff:
                        continue
                    os.unlink(entry.path)
                    removed += 1
                except FileNotFoundError:
                    continue  # gone already (another drover pruning)
                except OSError as exc:
                    failed.append(exc)
    except FileNotFoundError:
        return removed
    except OSError as exc:
        failed.append(exc)
    if failed:
        log.warning("pruning %s: %d error(s), first: %s", directory, len(failed), failed[0])
    return removed
