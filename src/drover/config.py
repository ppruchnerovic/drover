"""User configuration from `~/.config/drover/config.toml`.

Only the keys that are used so far are read; unknown keys are ignored. A missing or
broken file gives the defaults (with a warning for a broken one), never an error.

```toml
[subagents]
stale_minutes = 30          # a subagent without an end marker counts as running this long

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
    stale = data.get("subagents", {}).get("stale_minutes", defaults.subagent_stale_minutes)
    if not isinstance(stale, int | float) or isinstance(stale, bool) or stale < 0:
        log.warning("ignoring subagents.stale_minutes = %r in %s", stale, path)
        stale = defaults.subagent_stale_minutes
    windows = {
        str(k): v
        for k, v in data.get("windows", {}).items()
        if isinstance(v, int) and not isinstance(v, bool) and v > 0
    }
    return Config(subagent_stale_minutes=float(stale), windows=windows)
