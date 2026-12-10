"""`drover statusline`: the cache file it writes and how it runs the wrapped command."""

import io
import json
import os
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import FIX

from drover import cli, statusline
from drover.adapters import claude, copilot
from drover.statusline_cache import read_statusline_cache

NOW = 1_796_900_000
PAYLOADS = FIX / "statusline"
# The numbers in the scrubbed payload fixtures.
CLAUDE_SID = "00000000-0000-4000-8000-00000000c1a0"
COPILOT_SID = "00000000-0000-4000-8000-00000000c0b1"


def payload(kind: str) -> dict:
    return json.loads((PAYLOADS / f"{kind}.json").read_text())


def run(argv: list[str], data: dict | bytes | str | None) -> int:
    if isinstance(data, dict):
        data = json.dumps(data)
    if isinstance(data, str):
        data = data.encode()
    return statusline.main(argv, stdin=io.BytesIO(data or b""), now=NOW)


def cache_file(isolated_cache_home: Path, kind: str, sid: str) -> Path:
    return isolated_cache_home / "drover" / kind / f"{sid}.json"


def cache_dir_entries(isolated_cache_home: Path, kind: str) -> list[str]:
    directory = isolated_cache_home / "drover" / kind
    return sorted(os.listdir(directory)) if directory.exists() else []


def py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


# --- the cache file -----------------------------------------------------------------


def test_claude_payload_writes_the_cache_file(isolated_cache_home, capsys):
    data = payload("claude")
    assert run(["claude"], data) == 0
    path = cache_file(isolated_cache_home, "claude", CLAUDE_SID)
    usage = data["context_window"]["current_usage"]
    tokens = (
        usage["input_tokens"]
        + usage["cache_creation_input_tokens"]
        + usage["cache_read_input_tokens"]
    )
    assert json.loads(path.read_text()) == {
        "session_id": CLAUDE_SID,
        "model": data["model"]["id"],
        "context_window_size": data["context_window"]["context_window_size"],
        "used_percentage": data["context_window"]["used_percentage"],
        "tokens": tokens,
        "ts": NOW,
    }
    # One line of compact JSON, like the shell writers' `jq tojson`.
    assert path.read_text().count("\n") == 1 and ", " not in path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert cache_dir_entries(isolated_cache_home, "claude") == [f"{CLAUDE_SID}.json"]


def test_copilot_payload_uses_the_current_context_fields(isolated_cache_home):
    data = payload("copilot")
    cw = data["context_window"]
    # The session totals differ from the current context: the test would catch a mix-up.
    assert cw["used_percentage"] != cw["current_context_used_percentage"]
    assert cw["total_tokens"] != cw["current_context_tokens"]
    assert run(["copilot"], data) == 0
    assert json.loads(cache_file(isolated_cache_home, "copilot", COPILOT_SID).read_text()) == {
        "session_id": COPILOT_SID,
        "model": data["model"]["id"],
        "context_window_size": cw["displayed_context_limit"],
        "used_percentage": cw["current_context_used_percentage"],
        "tokens": cw["current_context_tokens"],
        "ts": NOW,
    }


@pytest.mark.parametrize("kind", ["claude", "copilot"])
def test_drover_reads_what_the_wrapper_writes(isolated_cache_home, kind):
    data = payload(kind)
    run([kind], data)
    sid = data["session_id"]
    now = datetime.fromtimestamp(NOW + 10, UTC)
    ctx = read_statusline_cache(cache_file(isolated_cache_home, kind, sid), now)
    assert ctx is not None and ctx.exact
    shown = statusline.context_numbers(kind, data)[1]
    assert ctx.percent == pytest.approx(shown, abs=0.5)


def test_null_current_usage_writes_null_tokens(isolated_cache_home):
    data = payload("claude")
    data["context_window"]["current_usage"] = None  # before the first API response
    run(["claude"], data)
    written = json.loads(cache_file(isolated_cache_home, "claude", CLAUDE_SID).read_text())
    assert written["tokens"] is None
    assert written["context_window_size"] == data["context_window"]["context_window_size"]


def test_missing_and_odd_fields_become_null(isolated_cache_home):
    data = {
        "session_id": CLAUDE_SID,
        "model": "opus",  # not an object
        "context_window": {"context_window_size": "1M", "used_percentage": True},
    }
    run(["claude"], data)
    written = json.loads(cache_file(isolated_cache_home, "claude", CLAUDE_SID).read_text())
    assert written == {
        "session_id": CLAUDE_SID,
        "model": None,
        "context_window_size": None,
        "used_percentage": None,
        "tokens": None,
        "ts": NOW,
    }


def test_claude_tokens_formula():
    assert statusline.claude_tokens({"input_tokens": 1, "cache_read_input_tokens": 5}) == 6
    assert statusline.claude_tokens({"input_tokens": 1, "cache_read_input_tokens": None}) == 1
    assert statusline.claude_tokens({"input_tokens": "1"}) is None
    assert statusline.claude_tokens(None) is None


def test_the_session_id_pattern_is_the_adapters_one():
    assert statusline.SESSION_ID.pattern == claude._SESSION_ID.pattern
    assert statusline.SESSION_ID.pattern == copilot._SESSION_ID.pattern


@pytest.mark.parametrize(
    "sid",
    [None, 42, "", "../etc/passwd", "a/b", ".hidden", "-x", "a b", "é", "a" * 129],
)
def test_invalid_session_id_writes_nothing(isolated_cache_home, sid, capsys):
    data = payload("claude")
    data["session_id"] = sid
    assert run(["claude"], data) == 0
    assert cache_dir_entries(isolated_cache_home, "claude") == []
    assert capsys.readouterr().out.strip()  # the line is still printed


def test_session_id_of_128_characters_is_fine(isolated_cache_home):
    data = payload("claude") | {"session_id": "a" * 128}
    run(["claude"], data)
    assert cache_file(isolated_cache_home, "claude", "a" * 128).exists()


@pytest.mark.parametrize("raw", [b"", b"{not json", b"\xff\xfe", b"[1, 2]", b"null"])
def test_bad_input_writes_nothing(isolated_cache_home, raw, capsys):
    assert run(["claude"], raw) == 0
    assert cache_dir_entries(isolated_cache_home, "claude") == []
    assert capsys.readouterr().out == "drover: no statusline input\n"


def test_tty_stdin_is_not_read(isolated_cache_home, capsys):
    class Tty(io.BytesIO):
        def isatty(self) -> bool:
            return True

        def read(self, *args) -> bytes:
            raise AssertionError("a terminal must not be read")

    assert statusline.main(["claude"], stdin=Tty(), now=NOW) == 0
    assert cache_dir_entries(isolated_cache_home, "claude") == []
    assert capsys.readouterr().out == "drover: no statusline input\n"


def test_an_existing_file_is_replaced(isolated_cache_home):
    run(["claude"], payload("claude"))
    path = cache_file(isolated_cache_home, "claude", CLAUDE_SID)
    data = payload("claude")
    data["context_window"]["used_percentage"] = 50
    run(["claude"], data)
    assert json.loads(path.read_text())["used_percentage"] == 50
    assert cache_dir_entries(isolated_cache_home, "claude") == [path.name]


def test_cache_errors_are_ignored(isolated_cache_home, capsys):
    # The kind's cache dir is a file: no cache, but the statusline still works.
    (isolated_cache_home / "drover").mkdir()
    (isolated_cache_home / "drover" / "claude").write_text("")
    assert run(["claude"], payload("claude")) == 0
    assert capsys.readouterr().out.strip()


def test_failed_write_leaves_no_temp_file(tmp_path, monkeypatch):
    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(statusline.os, "replace", fail)
    record = statusline.cache_record("claude", payload("claude"), NOW)
    with pytest.raises(OSError):
        statusline.write_cache(str(tmp_path), record)
    assert os.listdir(tmp_path) == []


# --- the line without CMD -------------------------------------------------------------


def test_no_cmd_prints_model_and_context(capsys):
    data = payload("claude")
    assert run(["claude"], data) == 0
    pct = data["context_window"]["used_percentage"]
    assert capsys.readouterr().out == f"{data['model']['display_name']} · {pct:.0f}%\n"


def test_no_cmd_copilot_line_uses_the_current_context(capsys):
    data = payload("copilot")
    run(["copilot"], data)
    pct = data["context_window"]["current_context_used_percentage"]
    assert capsys.readouterr().out == f"{data['model']['display_name']} · {pct:.0f}%\n"


def test_no_cmd_without_numbers_prints_the_model(capsys):
    run(["claude"], {"session_id": CLAUDE_SID, "model": {"id": "claude-x"}})
    assert capsys.readouterr().out == "claude-x\n"


def test_empty_cmd_after_separator_is_no_cmd(capsys):
    assert run(["claude", "--"], payload("claude")) == 0
    assert "·" in capsys.readouterr().out


# --- the wrapped command --------------------------------------------------------------


def test_cmd_gets_the_same_stdin_and_its_output_passes_through(isolated_cache_home, capfd):
    raw = json.dumps(payload("claude")).encode()
    code = run(
        ["claude", "--", *py("import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())")], raw
    )
    assert code == 0
    out = capfd.readouterr().out
    assert out.encode() == raw  # nothing of drover's own
    assert cache_file(isolated_cache_home, "claude", CLAUDE_SID).exists()


def test_cmd_options_are_not_taken_for_drovers(capfd):
    code = run(["claude", "--", *py("import sys; print(sys.argv[1:])"), "--help", "-x", "--"], b"")
    assert code == 0
    assert capfd.readouterr().out == "['--help', '-x', '--']\n"


def test_cmd_stderr_passes_through(capfd):
    run(["claude", "--", *py("import sys; sys.stderr.write('oops')")], b"{}")
    assert capfd.readouterr().err == "oops"


def test_cmd_exit_code_passes_through():
    assert run(["claude", "--", *py("raise SystemExit(3)")], payload("claude")) == 3


def test_cmd_killed_by_a_signal_gives_128_plus_n():
    code = run(
        ["claude", "--", *py("import os, signal; os.kill(os.getpid(), signal.SIGTERM)")], b""
    )
    assert code == 128 + 15


def test_missing_cmd_gives_127(isolated_cache_home, capfd):
    assert run(["claude", "--", "/nonexistent/statusline.sh"], payload("claude")) == 127
    err = capfd.readouterr().err
    assert err == "drover statusline: /nonexistent/statusline.sh: command not found\n"
    # The cache is written before the command runs.
    assert cache_file(isolated_cache_home, "claude", CLAUDE_SID).exists()


def test_cmd_that_cannot_run_gives_126(tmp_path, capfd):
    script = tmp_path / "statusline.sh"
    script.write_text("#!/bin/sh\necho hi\n")  # not executable
    assert run(["claude", "--", str(script)], b"") == 126
    assert capfd.readouterr().err.startswith(f"drover statusline: {script}: ")


def test_tty_stdin_is_inherited_by_cmd(capfd):
    class Tty(io.BytesIO):
        def isatty(self) -> bool:
            return True

    code = statusline.main(["claude", "--", *py("print('ran')")], stdin=Tty(), now=NOW)
    assert code == 0
    assert capfd.readouterr().out == "ran\n"


# --- arguments ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv", [[], ["codex"], ["claude", "copilot"], ["claude", "extra", "--", "x"], ["--", "x"]]
)
def test_bad_arguments_give_usage_and_2(argv, capsys):
    assert run(argv, b"") == 2
    err = capsys.readouterr().err
    assert err.startswith(statusline.USAGE)


def test_help(capsys):
    assert statusline.main(["--help"]) == 0
    assert capsys.readouterr().out.startswith(statusline.USAGE)


def test_cli_hands_statusline_over(monkeypatch, isolated_cache_home, capsys):
    monkeypatch.setattr(
        sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(payload("copilot")).encode()))
    )
    assert cli.main(["statusline", "copilot"]) == 0
    assert cache_file(isolated_cache_home, "copilot", COPILOT_SID).exists()
    assert "·" in capsys.readouterr().out


def test_statusline_does_not_load_the_app():
    # Runs on every statusline refresh: the fast path must not import herdr, the
    # collector, the adapters or Textual.
    import subprocess

    code = (
        "import sys; from drover.cli import main; "
        "main(['statusline', 'claude']); "
        "heavy = [m for m in sys.modules if m.startswith(('drover.', 'textual', 'asyncio'))]; "
        "sys.stderr.write(repr(sorted(heavy)))"
    )
    proc = subprocess.run(py(code), input=b"", capture_output=True, check=True)
    assert proc.stderr.decode() == "['drover.cli', 'drover.statusline']"


def test_cli_help_lists_statusline(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "statusline" in capsys.readouterr().out
