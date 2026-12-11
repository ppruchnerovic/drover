"""Compare drover's Claude context estimate with the exact numbers from the statusline.

Development check for PLAN.md "Done when: context % within 2 points of the statusline".
Needs `drover statusline claude` as Claude Code's statusline command (README "Exact
context"), which writes `~/.cache/drover/claude/<session_id>.json` on every refresh.
For each live Claude agent it prints the cache file's numbers next to drover's estimate
from the session files. Only numbers are printed, never pane text.

Usage: uv run python tools/check_claude_context.py
"""

from __future__ import annotations

import sys

from context_check import check

from drover.adapters.claude import ClaudeAdapter

if __name__ == "__main__":
    sys.exit(check("claude", ClaudeAdapter))
