"""User configuration from `~/.config/drover/config.toml`.

Only the keys that are used so far are read; unknown keys are ignored. A missing or
broken file gives the defaults (with a warning for a broken one), never an error.

```toml
[subagents]
stale_minutes = 30          # a subagent without an end marker counts as running this long

[refresh]
idle_seconds = 30           # how often idle agents' session files are re-read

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


@dataclass(frozen=True)
class Config:
    subagent_stale_minutes: float = 30.0
    idle_refresh_seconds: float = 30.0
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
    windows = {
        str(k): v
        for k, v in data.get("windows", {}).items()
        if isinstance(v, int) and not isinstance(v, bool) and v > 0
    }
    return Config(subagent_stale_minutes=stale, idle_refresh_seconds=idle, windows=windows)


def _number(data: dict, section: str, key: str, default: float, path: Path) -> float:
    """A non-negative number from `[section] key`, else `default` (with a warning if set)."""
    table = data.get(section, {})
    value = table.get(key, default) if isinstance(table, dict) else default
    if not isinstance(value, int | float) or isinstance(value, bool) or value < 0:
        log.warning("ignoring %s.%s = %r in %s", section, key, value, path)
        return default
    return float(value)
