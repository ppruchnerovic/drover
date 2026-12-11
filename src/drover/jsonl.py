"""Incremental reader for append-only JSONL session files.

`JsonlTail.read_new()` returns the objects appended since the last call. The first call
only parses the last `first_read_bytes` of the file, because some transcripts are tens
of megabytes and the state drover needs (latest model, usage, tool calls) is near the
end. A call on an unchanged file costs one `stat`.

If the file shrinks or is replaced, the reader starts over and sets `restarted`, so the
caller can drop the state it built from the old content. Lines that are not valid JSON
objects are skipped. A last line without a newline is held back until it is complete.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

DEFAULT_FIRST_READ = 2 * 1024 * 1024


class JsonlTail:
    def __init__(self, path: Path, first_read_bytes: int = DEFAULT_FIRST_READ):
        self.path = path
        self.first_read_bytes = first_read_bytes
        self.offset: int | None = None  # None = not read yet
        self.mtime_ns: int | None = None  # of the last stat, None if the file was missing
        self.restarted = False  # True if the last read_new() started from scratch
        self.partial_start = False  # True if the current content was read from mid-file
        self.start = 0  # byte where the current content starts (> 0 when partial_start)
        self._ino: int | None = None
        self._pending = b""

    def read_new(self) -> list[dict[str, Any]]:
        self.restarted = False
        try:
            st = os.stat(self.path)
        except OSError:
            self.mtime_ns = None
            return []
        self.mtime_ns = st.st_mtime_ns
        if self.offset is not None and (st.st_ino != self._ino or st.st_size < self.offset):
            self.offset = None  # truncated or replaced
        if self.offset is not None and st.st_size == self.offset:
            return []

        try:
            with open(self.path, "rb") as f:
                if self.offset is None:
                    start = self._first_start(f, st.st_size)
                    self._pending = b""
                    self.restarted = True
                    self.partial_start = start > 0
                    self.start = start
                else:
                    start = self.offset
                f.seek(start)
                data = f.read(st.st_size - start)
        except OSError:
            return []

        self._ino = st.st_ino
        self.offset = start + len(data)
        lines = (self._pending + data).split(b"\n")
        self._pending = lines.pop()  # b"" when the data ended with a newline
        return [obj for line in lines if (obj := _parse(line)) is not None]

    def _first_start(self, f, size: int) -> int:
        """Where the first read starts: the beginning of the first whole line in the
        last `first_read_bytes` of the file."""
        if size <= self.first_read_bytes:
            return 0
        start = size - self.first_read_bytes
        f.seek(start - 1)
        if f.read(1) == b"\n":
            return start
        f.readline()  # skip the rest of the cut line
        return f.tell()


def _parse(line: bytes) -> dict[str, Any] | None:
    if not line.strip():
        return None
    try:
        obj = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return None
    return obj if isinstance(obj, dict) else None


def read_first(path: Path, max_bytes: int = 1024 * 1024) -> dict[str, Any] | None:
    """The first line of a JSONL file as an object, or None."""
    try:
        with open(path, "rb") as f:
            return _parse(f.readline(max_bytes))
    except OSError:
        return None


def read_matching(path: Path, end: int, match: Callable[[bytes], bool]) -> list[dict[str, Any]]:
    """The objects on the whole lines before byte `end` for which `match(line)` is true.

    For the part of a file a `JsonlTail` skipped on its first read: `match` is a cheap
    bytes test, so only the few lines an adapter needs from there get parsed.
    """
    out = []
    try:
        with open(path, "rb") as f:
            while f.tell() < end and (line := f.readline()):
                if line.endswith(b"\n") and match(line) and (obj := _parse(line)) is not None:
                    out.append(obj)
    except OSError:
        return out
    return out
