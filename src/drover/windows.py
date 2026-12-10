"""Model ID → context-window size, from `windows.toml` plus the user's overrides."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from importlib.resources import files

_SUFFIX = re.compile(r"\[(\d+)([km])\]$", re.IGNORECASE)


def default_windows(kind: str) -> dict[str, int]:
    """The packaged table for one agent kind (a section of windows.toml)."""
    data = tomllib.loads(files("drover").joinpath("windows.toml").read_text())
    return dict(data.get(kind, {}))


def window_for(model: str | None, table: Mapping[str, int]) -> int | None:
    """Window size for `model`: an explicit `[1m]`-style suffix, an exact key, or the
    longest key that is a prefix of the model ID. None when nothing matches."""
    if not model:
        return None
    if m := _SUFFIX.search(model):
        return int(m.group(1)) * (1_000_000 if m.group(2).lower() == "m" else 1_000)
    if model in table:
        return table[model]
    prefixes = [k for k in table if model.startswith(k)]
    return table[max(prefixes, key=len)] if prefixes else None
