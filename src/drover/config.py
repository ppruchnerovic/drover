"""User configuration from `~/.config/drover/config.toml`.

Only the keys that are used so far are read; unknown keys are ignored. A missing or
broken file gives the defaults (with a warning for a broken one), never an error.

```toml
[subagents]
stale_minutes = 30          # a subagent without an end marker counts as running this long

[refresh]
poll_seconds = 5            # how often the UI asks herdr for the live agents (min 0.5)
idle_seconds = 30           # how often idle agents' session files are re-read

[context]                   # the context bar is green below yellow_percent,
yellow_percent = 60         # yellow from there up to red_percent
red_percent = 85            # and red from there on

[windows]                   # extra or overriding context-window sizes, see windows.toml
"claude-opus-5-5" = 1_000_000
```
"""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

# A shorter poll would start `herdr api snapshot` faster than it is useful.
MIN_POLL_SECONDS = 0.5


@dataclass(frozen=True)
class Config:
    subagent_stale_minutes: float = 30.0
    idle_refresh_seconds: float = 30.0
    poll_seconds: float = 5.0
    context_yellow_percent: float = 60.0
    context_red_percent: float = 85.0
    windows: dict[str, int] = field(default_factory=dict)


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "drover" / "config.toml"


def load_config(path: Path | None = None) -> Config:
    path = path or config_path()
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        return Config()
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        log.warning("ignoring %s: %s", path, exc)
        return Config()

    defaults = Config()
    stale = _number(data, "subagents", "stale_minutes", defaults.subagent_stale_minutes, path)
    idle = _number(data, "refresh", "idle_seconds", defaults.idle_refresh_seconds, path)
    poll = _number(
        data, "refresh", "poll_seconds", defaults.poll_seconds, path, minimum=MIN_POLL_SECONDS
    )
    yellow = _number(data, "context", "yellow_percent", defaults.context_yellow_percent, path)
    red = _number(data, "context", "red_percent", defaults.context_red_percent, path)
    tables = data.get("windows", {})
    windows = {
        str(k): v
        for k, v in (tables.items() if isinstance(tables, dict) else ())
        if isinstance(v, int) and not isinstance(v, bool) and v > 0
    }
    return Config(
        subagent_stale_minutes=stale,
        idle_refresh_seconds=idle,
        poll_seconds=poll,
        context_yellow_percent=yellow,
        context_red_percent=red,
        windows=windows,
    )


def _number(
    data: dict, section: str, key: str, default: float, path: Path, minimum: float = 0.0
) -> float:
    """A number of at least `minimum` from `[section] key`, else `default` (with a
    warning if set)."""
    table = data.get(section, {})
    value = table.get(key, default) if isinstance(table, dict) else default
    if not isinstance(value, int | float) or isinstance(value, bool) or value < minimum:
        log.warning("ignoring %s.%s = %r in %s", section, key, value, path)
        return default
    return float(value)
