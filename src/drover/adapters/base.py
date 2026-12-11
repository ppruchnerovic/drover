"""The interface every agent adapter implements.

An adapter turns one agent kind's session files into `SessionDetails`. The collector
keeps one adapter instance per kind for the life of the app and calls `read()` with the
session ID herdr reports, on every refresh. So an adapter:

- keeps per-session read state (byte offsets, see `drover.jsonl.JsonlTail`) and only
  parses what was appended since the last call; a call on unchanged files costs a few
  `stat`s;
- finds the session files from the session ID alone (no cwd or slug guessing);
- skips entries and fields it does not understand, and returns what it found;
- returns None when it has no files for the session.

`read()` never raises: an unexpected error is logged and gives None, so one broken
session file cannot take down the app. Subclasses implement `_read()`.

To add an agent kind: subclass `Adapter`, set `kind` to herdr's agent name, implement
`_read()` (and `forget()` if you keep state), and add the kind's model windows to
`windows.toml`. `drover.adapters.claude` is the reference implementation.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from typing import ClassVar

from drover.model import SessionDetails

log = logging.getLogger(__name__)


class Adapter(ABC):
    kind: ClassVar[str]  # herdr's `agent` value, e.g. "claude"

    def read(self, session_id: str, now: datetime | None = None) -> SessionDetails | None:
        """Details for one session, or None if there are no session files for it.

        `now` is the reference time for time-based states (stale subagents); tests
        pass a fixed value.
        """
        try:
            return self._read(session_id, now or datetime.now(UTC))
        except Exception:
            log.warning("%s adapter failed on session %s", self.kind, session_id, exc_info=True)
            return None

    @abstractmethod
    def _read(self, session_id: str, now: datetime) -> SessionDetails | None: ...

    def forget(self, session_id: str) -> None:  # noqa: B027 - optional hook
        """Drop the read state of a session that is no longer live."""
