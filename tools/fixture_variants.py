"""Turn the scrubbed Claude fixtures into ones that cover every subagent state.

The plain-subagent session had five finished background subagents. This makes:
- agent-af556d2874087e283 running: `finished` removed from its meta, and its
  task-notification removed from the parent transcript;
- agent-ad7d64ef125112435 failed: its task-notification status set to "failed".

The workflow session had one finished run of seven agents. This makes it a run in
progress:
- its run file (written when a run ends) moves to `../claude-workflow-end/`, where
  tests copy it back to end the run, and the parent's task-notification for the run
  (and the user entry that delivered it) is removed;
- agents a1d86d3122a0ed4ef and a7414327e90b3dc72 running: their journal `result`
  lines removed;
- agent a1ec5e83b32b8ad50 failed: its `result` line becomes a `failed` line, and its
  state in the moved run file `error`;
- the other four are done.

Usage: python3 -I tools/fixture_variants.py tests/fixtures/claude
"""

import json
import sys
from pathlib import Path

SESSION = "00000000-0000-4000-8000-00000000c1a0"
RUNNING = "af556d2874087e283"
FAILED = "ad7d64ef125112435"

WF_SESSION = "00000000-0000-4000-8000-00000000c1f0"
RUN = "wf_60f8bd7b-aac"
RUN_TASK = "w8pqxjttn"
WF_RUNNING = ("a1d86d3122a0ed4ef", "a7414327e90b3dc72")
WF_FAILED = "a1ec5e83b32b8ad50"


def plain(root: Path) -> None:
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


def workflow(root: Path) -> None:
    run_file = root / WF_SESSION / "workflows" / f"{RUN}.json"
    end_dir = root.parent / "claude-workflow-end"
    if run_file.exists():
        run = json.loads(run_file.read_text())
        for agent in run["workflowProgress"]:
            if agent.get("agentId") == WF_FAILED:
                agent["state"] = "error"
        end_dir.mkdir(exist_ok=True)
        (end_dir / run_file.name).write_text(json.dumps(run, indent=1) + "\n")
        run_file.unlink()
        run_file.parent.rmdir()

    journal = root / WF_SESSION / "subagents" / "workflows" / RUN / "journal.jsonl"
    out = []
    for line in journal.read_text().splitlines():
        e = json.loads(line)
        if e.get("type") == "result" and e.get("agentId") in WF_RUNNING:
            continue
        if e.get("type") == "result" and e.get("agentId") == WF_FAILED:
            failed = {"type": "failed", "key": e["key"], "agentId": WF_FAILED}
            line = json.dumps(failed, separators=(",", ":"))
        out.append(line)
    journal.write_text("\n".join(out) + "\n")

    # The run's end: its task-notification (queue-operation) and the user entry that
    # delivered it (the run's was the session's only task-notification).
    parent = root / f"{WF_SESSION}.jsonl"
    kept = [
        line
        for line in parent.read_text().splitlines()
        if f"<task-id>{RUN_TASK}</task-id>" not in line
        and (json.loads(line).get("origin") or {}).get("kind") != "task-notification"
    ]
    parent.write_text("\n".join(kept) + "\n")
    print(f"{RUN}: running {', '.join(WF_RUNNING)}, failed {WF_FAILED}")


root = Path(sys.argv[1])
plain(root)
if (root / f"{WF_SESSION}.jsonl").exists():
    workflow(root)
