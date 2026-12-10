"""Turn the scrubbed Claude fixture into one with running and failed subagents.

The source session had five finished background subagents. This makes:
- agent-af556d2874087e283 running: `finished` removed from its meta, and its
  task-notification removed from the parent transcript;
- agent-ad7d64ef125112435 failed: its task-notification status set to "failed".

Usage: python3 -I tools/fixture_variants.py tests/fixtures/claude
"""

import json
import sys
from pathlib import Path

SESSION = "00000000-0000-4000-8000-00000000c1a0"
RUNNING = "af556d2874087e283"
FAILED = "ad7d64ef125112435"

root = Path(sys.argv[1])
meta = root / SESSION / "subagents" / f"agent-{RUNNING}.meta.json"
m = json.loads(meta.read_text())
m.pop("finished", None)
meta.write_text(json.dumps(m, indent=1) + "\n")

parent = root / f"{SESSION}.jsonl"
out = []
for line in parent.read_text().splitlines():
    if f"<task-id>{RUNNING}</task-id>" in line:
        continue
    if f"<task-id>{FAILED}</task-id>" in line:
        line = line.replace("<status>completed</status>", "<status>failed</status>")
    out.append(line)
parent.write_text("\n".join(out) + "\n")
print(f"running: {RUNNING}, failed: {FAILED}")
