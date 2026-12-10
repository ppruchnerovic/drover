"""Pruning the statusline caches at startup (`statusline_cache.prune_statusline_caches`)."""

import logging
import os
import time
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import fixture_snapshot

from drover import cli, statusline_cache
from drover.collector import Collector
from drover.config import Config
from drover.statusline_cache import (
    PRUNE_AFTER,
    prune_statusline_cache,
    prune_statusline_caches,
)
from drover.ui import app as ui_app
from drover.ui.app import DroverApp

NOW = 1_800_000_000.0  # epoch seconds
SID = "00000000-0000-4000-8000-0000000000{:02d}"


def put(path: Path, age: timedelta, body: str = "{}\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_dir():
        path.write_text(body)
    t = NOW - age.total_seconds()
    os.utime(path, (t, t), follow_symlinks=False)
    return path


def names(directory: Path) -> set[str]:
    return {p.name for p in directory.iterdir()}


def test_deletes_json_files_older_than_seven_days_and_keeps_newer_ones(tmp_path):
    old = [
        put(tmp_path / f"{SID.format(i)}.json", timedelta(days=7, seconds=1 + i)) for i in range(3)
    ]
    new = [
        put(tmp_path / f"{SID.format(10)}.json", timedelta(seconds=5)),
        put(tmp_path / f"{SID.format(11)}.json", timedelta(days=6, hours=23)),
        put(tmp_path / f"{SID.format(12)}.json", PRUNE_AFTER),  # exactly 7 days: kept
        put(tmp_path / f"{SID.format(13)}.json", -timedelta(hours=1)),  # clock skew
    ]
    assert prune_statusline_cache(tmp_path, NOW) == 3
    assert names(tmp_path) == {p.name for p in new}
    assert not any(p.exists() for p in old)


def test_keeps_everything_that_is_not_a_session_file(tmp_path):
    month = timedelta(days=30)
    kept = {
        put(tmp_path / f".{SID.format(1)}.Ab12Cd", month).name,  # private-claude-repo temp file
        put(tmp_path / f".{SID.format(2)}.4242", month).name,  # private-copilot-repo temp file
        put(tmp_path / ".hidden.json", month).name,
        put(tmp_path / "notes.txt", month).name,
        put(tmp_path / "data.json.bak", month).name,
    }
    sub = tmp_path / "old.json"
    sub.mkdir()
    put(sub / f"{SID.format(3)}.json", month)  # not below the cache dir itself
    put(sub, month)
    kept.add(sub.name)
    target = put(tmp_path.parent / f"{tmp_path.name}-target.json", month)
    link = tmp_path / f"{SID.format(4)}.json"
    link.symlink_to(target)
    t = NOW - month.total_seconds()
    os.utime(link, (t, t), follow_symlinks=False)
    kept.add(link.name)

    assert prune_statusline_cache(tmp_path, NOW) == 0
    assert names(tmp_path) == kept
    assert (sub / f"{SID.format(3)}.json").exists()
    assert target.exists()


def test_a_missing_directory_deletes_nothing(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        assert prune_statusline_cache(tmp_path / "not-opted-in", NOW) == 0
    assert caplog.records == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")
def test_an_unreadable_directory_is_logged_not_raised(tmp_path, caplog):
    put(tmp_path / f"{SID.format(1)}.json", timedelta(days=30))
    tmp_path.chmod(0)
    try:
        with caplog.at_level(logging.WARNING):
            assert prune_statusline_cache(tmp_path, NOW) == 0
    finally:
        tmp_path.chmod(0o700)
    assert "pruning" in caplog.text
    assert (tmp_path / f"{SID.format(1)}.json").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")
def test_files_that_cannot_be_deleted_give_one_warning(tmp_path, caplog):
    for i in range(3):
        put(tmp_path / f"{SID.format(i)}.json", timedelta(days=30))
    tmp_path.chmod(0o500)
    try:
        with caplog.at_level(logging.WARNING):
            assert prune_statusline_cache(tmp_path, NOW) == 0
    finally:
        tmp_path.chmod(0o700)
    assert len(caplog.records) == 1
    assert "3 error(s)" in caplog.text
    assert len(names(tmp_path)) == 3


def test_prunes_both_kinds_under_the_cache_home(isolated_cache_home):
    drover = isolated_cache_home / "drover"
    for kind in ("claude", "copilot"):
        put(drover / kind / f"{SID.format(1)}.json", timedelta(days=8))
        put(drover / kind / f"{SID.format(2)}.json", timedelta(minutes=1))
    other = put(drover / "other" / f"{SID.format(1)}.json", timedelta(days=8))

    assert prune_statusline_caches(NOW) == {"claude": 1, "copilot": 1}
    for kind in ("claude", "copilot"):
        assert names(drover / kind) == {f"{SID.format(2)}.json"}
    assert other.exists()


def test_prune_never_raises(monkeypatch, caplog):
    def broken(kind):
        raise RuntimeError("no home")

    monkeypatch.setattr(statusline_cache, "default_cache_dir", broken)
    with caplog.at_level(logging.WARNING):
        assert prune_statusline_caches(NOW) == {"claude": 0, "copilot": 0}
    assert "pruning the claude statusline cache failed" in caplog.text


# Startup: both entry points prune.


def old_cache_file(cache_home: Path, kind: str) -> Path:
    path = cache_home / "drover" / kind / f"{SID.format(1)}.json"
    path.parent.mkdir(parents=True)
    path.write_text("{}\n")
    t = time.time() - timedelta(days=8).total_seconds()
    os.utime(path, (t, t))
    return path


def test_drover_snapshot_prunes_at_start(monkeypatch, adapters, isolated_cache_home):
    old = old_cache_file(isolated_cache_home, "claude")
    new = old.with_name(f"{SID.format(2)}.json")
    new.write_text("{}\n")
    monkeypatch.setattr(
        cli,
        "make_collector",
        lambda: Collector(adapters=adapters, source=fixture_snapshot, config=Config()),
    )
    assert cli.main(["snapshot"]) == 0
    assert not old.exists()
    assert new.exists()


def test_the_tui_prunes_at_start(monkeypatch, isolated_cache_home):
    old = old_cache_file(isolated_cache_home, "copilot")
    monkeypatch.setattr(DroverApp, "run", lambda self: None)
    assert ui_app.run() == 0
    assert not old.exists()
