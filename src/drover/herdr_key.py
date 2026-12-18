"""`drover herdr-key`: bind a herdr key to the plugin's popup action.

A herdr plugin cannot declare keys: a binding is a `[[keys.command]]` table in the
user's herdr config (`$HERDR_CONFIG_PATH`, else `~/.config/herdr/config.toml`). This
command writes that table for the user, between two marker lines so that it can find,
change and remove it again:

```toml
# >>> drover >>>
[[keys.command]]
key = "prefix+a"
type = "plugin_action"
command = "drover.popup"
description = "drover: agents in a popup"
# <<< drover <<<
```

It is the one place where drover writes outside its cache, and only when the user runs
it. The rest of the file is kept as it is: the block is appended (or replaced where it
stands), the old file is kept beside the config as `config.toml.bak-<date>-<time>`,
and nothing is written when the config is not valid TOML, when it already binds the key
to something else, or when nothing would change. Afterwards herdr is asked to reload
its config.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

BEGIN = "# >>> drover >>>"
END = "# <<< drover <<<"
DEFAULT_KEY = "prefix+a"  # free in herdr 0.9.5's default bindings
PLUGIN_ID = "drover"
ACTION_ID = "popup"  # the `popup` action of herdr-plugin.toml

_BLOCK = re.compile(rf"^{re.escape(BEGIN)}\n.*?^{re.escape(END)}(\n|\Z)", re.DOTALL | re.MULTILINE)


class HerdrKeyError(Exception):
    """Why the config was left as it is."""


@dataclass(frozen=True)
class Change:
    text: str  # the config afterwards
    what: str  # added | changed | removed | unchanged


def herdr_config_path() -> Path:
    if path := os.environ.get("HERDR_CONFIG_PATH"):
        return Path(path)
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "herdr" / "config.toml"


def block(key: str) -> str:
    return (
        f"{BEGIN}\n"
        "[[keys.command]]\n"
        f'key = "{key}"\n'
        'type = "plugin_action"\n'
        f'command = "{PLUGIN_ID}.{ACTION_ID}"\n'
        'description = "drover: agents in a popup"\n'
        f"{END}\n"
    )


def check_key(key: str) -> str:
    key = key.strip()
    if not key or any(c in '"\\' or c.isspace() or not c.isprintable() for c in key):
        raise HerdrKeyError(f"not a herdr key: {key!r} (for example prefix+a or ctrl+alt+a)")
    return key


def _split(text: str) -> tuple[str, str | None, str]:
    """The text before drover's block, the block (None without one) and the text after."""
    match = _BLOCK.search(text)
    if match is None:
        if any(line.strip() in (BEGIN, END) for line in text.splitlines()):
            raise HerdrKeyError(f"found a damaged drover block ({BEGIN} … {END}): fix it by hand")
        return text, None, ""
    return text[: match.start()], match.group(0), text[match.end() :]


def _parse(text: str) -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise HerdrKeyError(f"it is not valid TOML ({exc})") from exc


def _same(a: object, b: str) -> bool:
    return isinstance(a, str) and a.replace(" ", "").lower() == b.lower()


def bound_to(config: dict[str, Any], key: str) -> str | None:
    """What the config binds `key` to, None when it is free there. herdr's built-in
    defaults are not known here: only what the file says."""
    keys = config.get("keys")
    if not isinstance(keys, dict):
        return None
    for name, value in keys.items():
        if name == "command":
            for entry in value if isinstance(value, list) else []:
                if isinstance(entry, dict) and _same(entry.get("key"), key):
                    what = entry.get("description") or entry.get("command") or "a command"
                    return f"the custom command {what!r}"
        elif any(_same(v, key) for v in (value if isinstance(value, list) else [value])):
            return f"keys.{name}"
    return None


def with_key(text: str, key: str) -> Change:
    """The config with drover's block binding `key`."""
    key = check_key(key)
    before, old, after = _split(text)
    rest = before + after
    if owner := bound_to(_parse(rest), key):
        raise HerdrKeyError(f"it already binds {key} to {owner}: pick another key")
    new = block(key)
    if old is not None and old.rstrip("\n") == new.rstrip("\n"):
        return Change(text, "unchanged")
    if old is not None:
        result, what = before + new + after, "changed"
    else:
        result, what = (rest.rstrip("\n") + "\n\n" if rest.strip() else "") + new, "added"
    try:
        fits = bound_to(_parse(result), key) is not None
    except HerdrKeyError:
        fits = False
    if not fits:  # e.g. `keys.command` is something else than an array of tables
        raise HerdrKeyError("the binding does not fit into its [keys] section: add it by hand")
    return Change(result, what)


def without_key(text: str) -> Change:
    """The config without drover's block."""
    before, old, after = _split(text)
    if old is None:
        return Change(text, "unchanged")
    if before.endswith("\n\n"):  # the empty line that with_key put before the block
        before = before[:-1]
    if not after:
        before = before.rstrip("\n") + "\n" if before.strip() else ""
    return Change(before + after, "removed")


def write(path: Path, text: str, now: datetime) -> Path | None:
    """Replace the config with `text`. Returns the copy of the old file, None when
    there was none."""
    target = path.resolve()  # a symlinked config stays a symlink
    backup = None
    if target.exists():
        backup = target.with_name(f"{target.name}.bak-{now:%Y%m%d-%H%M%S}")
        shutil.copy2(target, backup)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.drover-tmp")
    tmp.write_text(text)
    if backup is not None:
        shutil.copymode(backup, tmp)
    os.replace(tmp, target)
    return backup


def _herdr(*args: str) -> subprocess.CompletedProcess[str] | None:
    """Run herdr; None when it is not installed or does not answer."""
    try:
        return subprocess.run(
            ["herdr", *args], capture_output=True, text=True, timeout=10, check=False
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None


def reload_herdr() -> bool:
    """Ask the running herdr to read its config again; False when none is running."""
    proc = _herdr("server", "reload-config")
    return proc is not None and proc.returncode == 0


def popup_action_installed() -> bool | None:
    """Whether herdr has the plugin's popup action; None when herdr cannot say."""
    proc = _herdr("plugin", "action", "list", "--plugin", PLUGIN_ID)
    if proc is None or proc.returncode != 0:
        return None
    try:
        actions = json.loads(proc.stdout)["result"]["actions"]
        return any(a["plugin_id"] == PLUGIN_ID and a["action_id"] == ACTION_ID for a in actions)
    except (ValueError, KeyError, TypeError):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="drover herdr-key",
        description="Bind a herdr key to 'drover: open in popup' by adding a marked "
        "[[keys.command]] block to herdr's config.toml, and have herdr reload it. "
        "The old config is kept beside it as config.toml.bak-<date>-<time>.",
    )
    parser.add_argument(
        "key",
        nargs="?",
        default=DEFAULT_KEY,
        help=f"the key in herdr's syntax (default: {DEFAULT_KEY}); run it again with "
        "another key to change it",
    )
    parser.add_argument("--remove", action="store_true", help="remove the block again")
    args = parser.parse_args(argv)

    path = herdr_config_path()
    try:
        try:
            text = path.read_text()
        except FileNotFoundError:
            text = ""
        change = without_key(text) if args.remove else with_key(text, args.key)
    except HerdrKeyError as exc:
        print(f"drover: {path} not changed: {exc}", file=sys.stderr)
        return 1
    except (OSError, UnicodeDecodeError) as exc:
        print(f"drover: cannot read {path}: {exc}", file=sys.stderr)
        return 1

    key = args.key.strip()
    if change.what == "unchanged":
        state = "has no drover key" if args.remove else f"already binds {key} to the drover popup"
        print(f"{path} {state}: nothing to do")
    else:
        try:
            backup = write(path, change.text, datetime.now())
        except OSError as exc:
            print(f"drover: cannot write {path}: {exc}", file=sys.stderr)
            return 1
        did = (
            "removed the drover key from" if args.remove else f"bound {key} to the drover popup in"
        )
        kept = f" (old file: {backup.name})" if backup else ""
        print(f"{did} {path}{kept}")
        if reload_herdr():
            print("herdr reloaded its config")
        else:
            print("no running herdr to reload: herdr reads the config at its next start")
    if not args.remove and popup_action_installed() is False:
        print(
            "drover: herdr does not have the plugin's popup action yet, so the key does "
            "nothing: herdr plugin install ppruchnerovic/drover (or herdr plugin update)",
            file=sys.stderr,
        )
    return 0
