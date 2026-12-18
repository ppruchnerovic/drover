"""`drover herdr-key`: the block it writes to herdr's config, and what it refuses."""

import subprocess
import tomllib
from datetime import datetime
from pathlib import Path

import pytest

from drover import cli, herdr_key
from drover.herdr_key import BEGIN, END, HerdrKeyError, block, with_key, without_key

ROOT = Path(__file__).parent.parent

# A config like the one drover's block is added to: other bindings, other tools' blocks.
CONFIG = """\
onboarding = false

[theme]
name = "gruvbox"

# >>> agent-diff-review >>>
[[keys.command]]
key = "prefix+d"
type = "popup"
command = "lazygit"
description = "review agent changes (lazygit)"
# <<< agent-diff-review <<<

[[keys.command]]
key = "prefix+i"
type = "plugin_action"
command = "codeforbreakfast.beady-eye.open"
"""


def commands(text: str) -> list[dict]:
    return tomllib.loads(text)["keys"]["command"]


class Calls(list):
    path: Path
    answers: dict


@pytest.fixture
def herdr_calls(monkeypatch, tmp_path):
    """A herdr config in tmp_path and a herdr that answers: the calls are recorded."""
    path = tmp_path / "herdr" / "config.toml"
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(path))
    calls = Calls()
    answers = {"reload": 0, "actions": ["open", "popup"]}

    def run(*args):
        calls.append(args)
        if args[:2] == ("server", "reload-config"):
            return subprocess.CompletedProcess(args, answers["reload"], "", "")
        listed = ",".join(f'{{"plugin_id":"drover","action_id":"{a}"}}' for a in answers["actions"])
        return subprocess.CompletedProcess(args, 0, f'{{"result":{{"actions":[{listed}]}}}}', "")

    monkeypatch.setattr(herdr_key, "_herdr", run)
    calls.path, calls.answers = path, answers
    return calls


def test_block_matches_the_plugin_manifest():
    manifest = tomllib.loads((ROOT / "herdr-plugin.toml").read_text())
    (entry,) = commands(block("prefix+a"))
    assert entry == {
        "key": "prefix+a",
        "type": "plugin_action",
        "command": f"{manifest['id']}.popup",
        "description": "drover: agents in a popup",
    }
    assert "popup" in [a["id"] for a in manifest["actions"]]
    # The action opens the pane that runs drover in popup mode.
    (pane,) = [p for p in manifest["panes"] if p["id"] == "popup"]
    assert pane["placement"] == "popup" and "drover --popup" in pane["command"][-1]
    assert "--entrypoint popup" in (ROOT / "herdr" / "popup.sh").read_text()


def test_with_key_appends_the_block_and_keeps_the_rest():
    change = with_key(CONFIG, "prefix+a")
    assert change.what == "added"
    assert change.text == CONFIG + "\n" + block("prefix+a")
    assert [c["key"] for c in commands(change.text)] == ["prefix+d", "prefix+i", "prefix+a"]
    # Again: nothing to do.
    assert with_key(change.text, "prefix+a") == herdr_key.Change(change.text, "unchanged")


@pytest.mark.parametrize("text", ["", "\n", "# only a comment", "onboarding = false"])
def test_with_key_on_a_config_without_bindings(text):
    change = with_key(text, " prefix+a ")
    assert change.text.endswith(block("prefix+a"))
    assert [c["key"] for c in commands(change.text)] == ["prefix+a"]
    if text.strip():
        assert change.text.startswith(text.rstrip("\n") + "\n\n" + BEGIN)


def test_with_key_changes_the_key_in_place():
    after = '\n[ui]\nagent_panel_sort = "spaces"\n'
    text = with_key(CONFIG, "prefix+a").text + after
    change = with_key(text, "ctrl+alt+a")
    assert change.what == "changed"
    assert change.text == CONFIG + "\n" + block("ctrl+alt+a") + after
    assert change.text.count(BEGIN) == change.text.count(END) == 1


@pytest.mark.parametrize(
    ("key", "owner"),
    [
        ("prefix+d", "review agent changes (lazygit)"),
        ("Prefix+I", "codeforbreakfast.beady-eye.open"),
        ("prefix+n", "keys.next_tab"),
        ("ctrl+a", "keys.prefix"),
        ("alt+z", "keys.zoom"),
    ],
)
def test_with_key_refuses_a_key_the_config_binds(key, owner):
    text = (
        CONFIG
        + '\n[keys]\nprefix = "ctrl+a"\nnext_tab = "prefix+n"\nzoom = ["prefix+z", "alt+z"]\n'
    )
    with pytest.raises(HerdrKeyError, match="already binds") as exc:
        with_key(text, key)
    assert owner in str(exc.value)
    # Its own earlier binding is not in the way.
    assert with_key(with_key(text, "prefix+a").text, "prefix+a").what == "unchanged"


@pytest.mark.parametrize("key", ["", "  ", 'a"b', "a\\b", "prefix + a", "prefix+a\nx = 1"])
def test_with_key_refuses_what_is_not_a_key(key):
    with pytest.raises(HerdrKeyError, match="not a herdr key"):
        with_key(CONFIG, key)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("[theme\nname = 1", "not valid TOML"),
        ('[keys]\ncommand = "lazygit"\n', "does not fit"),
        (f"{BEGIN}\n[[keys.command]]\n", "damaged drover block"),
        (f"[[keys.command]]\n{END}\n", "damaged drover block"),
    ],
)
def test_with_key_refuses_a_config_it_cannot_extend(text, reason):
    with pytest.raises(HerdrKeyError, match=reason):
        with_key(text, "prefix+a")


@pytest.mark.parametrize("text", [CONFIG, "", "onboarding = false\n"])
def test_without_key_restores_the_config(text):
    added = with_key(text, "prefix+a").text
    assert without_key(added) == herdr_key.Change(text, "removed")
    assert without_key(text) == herdr_key.Change(text, "unchanged")
    # Also from the middle of the file.
    more = added + "\n[ui]\nx = 1\n"
    assert without_key(more).text == (text + "\n[ui]\nx = 1\n" if text else "\n[ui]\nx = 1\n")


def test_write_keeps_the_old_file_and_follows_a_symlink(tmp_path):
    real = tmp_path / "dotfiles" / "herdr.toml"
    real.parent.mkdir()
    real.write_text(CONFIG)
    real.chmod(0o600)
    link = tmp_path / "config.toml"
    link.symlink_to(real)
    backup = herdr_key.write(link, "new = 1\n", datetime(2026, 12, 18, 9, 5, 7))
    assert backup == real.parent / "herdr.toml.bak-20261218-090507"
    assert backup.read_text() == CONFIG
    assert link.is_symlink() and real.read_text() == "new = 1\n"
    assert real.stat().st_mode & 0o777 == 0o600
    assert sorted(p.name for p in real.parent.iterdir()) == [real.name, backup.name]


def test_command_adds_changes_and_removes_the_key(herdr_calls, capsys):
    path = herdr_calls.path
    path.parent.mkdir()
    path.write_text(CONFIG)

    assert cli.main(["herdr-key"]) == 0
    assert path.read_text() == CONFIG + "\n" + block("prefix+a")
    (backup,) = [p for p in path.parent.iterdir() if p != path]
    assert backup.name.startswith("config.toml.bak-") and backup.read_text() == CONFIG
    out = capsys.readouterr()
    assert f"bound prefix+a to the drover popup in {path}" in out.out
    assert backup.name in out.out and "herdr reloaded its config" in out.out
    assert out.err == ""
    assert herdr_calls[0] == ("server", "reload-config")

    # Again: no write, no backup, no reload.
    del herdr_calls[:]
    assert cli.main(["herdr-key"]) == 0
    assert "nothing to do" in capsys.readouterr().out
    assert len(list(path.parent.iterdir())) == 2
    assert ("server", "reload-config") not in herdr_calls

    assert cli.main(["herdr-key", "ctrl+alt+a"]) == 0
    assert path.read_text() == CONFIG + "\n" + block("ctrl+alt+a")
    assert cli.main(["herdr-key", "--remove"]) == 0
    assert path.read_text() == CONFIG
    assert "removed the drover key" in capsys.readouterr().out
    assert cli.main(["herdr-key", "--remove"]) == 0
    assert "nothing to do" in capsys.readouterr().out


def test_command_creates_a_missing_config(herdr_calls, capsys):
    herdr_calls.answers["reload"] = 1  # no herdr running
    assert cli.main(["herdr-key"]) == 0
    assert herdr_calls.path.read_text() == block("prefix+a")
    assert list(herdr_calls.path.parent.iterdir()) == [herdr_calls.path]
    assert "herdr reads the config at its next start" in capsys.readouterr().out


def test_command_leaves_the_config_alone_when_it_refuses(herdr_calls, capsys):
    path = herdr_calls.path
    path.parent.mkdir()
    path.write_text(CONFIG)
    assert cli.main(["herdr-key", "prefix+d"]) == 1
    err = capsys.readouterr().err
    assert f"{path} not changed" in err and "pick another key" in err
    assert path.read_text() == CONFIG and list(path.parent.iterdir()) == [path]
    assert herdr_calls == []

    path.write_text("[broken")
    assert cli.main(["herdr-key"]) == 1
    assert "not valid TOML" in capsys.readouterr().err
    assert path.read_text() == "[broken"


def test_command_says_when_the_plugin_action_is_missing(herdr_calls, capsys):
    herdr_calls.answers["actions"] = ["open"]
    assert cli.main(["herdr-key"]) == 0
    assert "herdr plugin install ppruchnerovic/drover" in capsys.readouterr().err


def test_config_path(monkeypatch, tmp_path):
    monkeypatch.delenv("HERDR_CONFIG_PATH", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert herdr_key.herdr_config_path() == tmp_path / "herdr" / "config.toml"
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(tmp_path / "other.toml"))
    assert herdr_key.herdr_config_path() == tmp_path / "other.toml"
