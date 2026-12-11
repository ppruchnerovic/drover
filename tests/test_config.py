import pytest

from drover.config import Config, config_path, load_config
from drover.windows import default_windows, window_for


def test_defaults_when_missing(tmp_path):
    assert load_config(tmp_path / "none.toml") == Config()


def test_reads_values(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[subagents]\nstale_minutes = 10\n[windows]\n"m-1" = 5000\nbad = "x"\n')
    assert load_config(p) == Config(subagent_stale_minutes=10.0, windows={"m-1": 5000})


@pytest.mark.parametrize("body", ["not = [toml", '[subagents]\nstale_minutes = "soon"'])
def test_bad_values_fall_back(tmp_path, body):
    p = tmp_path / "c.toml"
    p.write_text(body)
    assert load_config(p) == Config()


def test_config_path_follows_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert config_path() == tmp_path / "drover" / "config.toml"


@pytest.mark.parametrize(
    ("model", "window"),
    [
        ("claude-opus-5-5", 1_000_000),
        ("claude-fable-5-2", 1_000_000),
        ("claude-haiku-4-5-20251001", 200_000),
        ("claude-opus-5-5[1m]", 1_000_000),
        ("claude-sonnet-4-6[200k]", 200_000),
        ("gpt-x", None),
        (None, None),
    ],
)
def test_window_for(model, window):
    assert window_for(model, default_windows("claude")) == window


def test_longest_prefix_wins():
    table = {"a": 1, "a-b": 2, "a-b-c": 3}
    assert window_for("a-b-c-d", table) == 3
    assert window_for("a-bx", table) == 2
    assert default_windows("no-such-kind") == {}


def test_refresh_idle_seconds(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text("[refresh]\nidle_seconds = 10\n")
    assert load_config(p).idle_refresh_seconds == 10.0
    p.write_text("[refresh]\nidle_seconds = -1\n")
    assert load_config(p).idle_refresh_seconds == 30.0
    p.write_text('refresh = "x"\n')
    assert load_config(p) == Config()


def test_poll_seconds(tmp_path):
    p = tmp_path / "c.toml"
    assert load_config(p).poll_seconds == 5.0
    p.write_text("[refresh]\npoll_seconds = 2\nidle_seconds = 10\n")
    assert load_config(p) == Config(poll_seconds=2.0, idle_refresh_seconds=10.0)
    # Too short a poll would only keep starting herdr: the default is used instead.
    for bad in ("0", "0.1", "-5", '"fast"', "true"):
        p.write_text(f"[refresh]\npoll_seconds = {bad}\n")
        assert load_config(p).poll_seconds == 5.0, bad
    p.write_text("[refresh]\npoll_seconds = 0.5\n")
    assert load_config(p).poll_seconds == 0.5


def test_context_thresholds(tmp_path):
    p = tmp_path / "c.toml"
    assert (Config().context_yellow_percent, Config().context_red_percent) == (60.0, 85.0)
    p.write_text("[context]\nyellow_percent = 50\nred_percent = 75.5\n")
    assert load_config(p) == Config(context_yellow_percent=50.0, context_red_percent=75.5)
    p.write_text('[context]\nyellow_percent = "low"\nred_percent = -1\n')
    assert load_config(p) == Config()
    p.write_text('context = 60\nwindows = "x"\n')
    assert load_config(p) == Config()
