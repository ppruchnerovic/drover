"""Build scrubbed test fixtures from real agent session files.

Keeps structure and numbers; replaces every string that is not on an allowlist (enum-like
keys, model names, IDs, timestamps) with "REDACTED", and fixed values for folders and
branches. Prompts, outputs, file paths, titles and names never reach the fixtures.

Usage (run with -I):
  python3 -I tools/scrub_fixtures.py claude  <session.jsonl>  <out_dir> [FAKE_SID]
  python3 -I tools/scrub_fixtures.py copilot <session_dir>    <out_dir>
  python3 -I tools/scrub_fixtures.py herdr   <snapshot.json>  <out_file> REAL_SID=FAKE_SID ...

After writing, every output file is checked for the user's home path and login name.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import sys
from pathlib import Path

REDACTED = "REDACTED"
FAKE_CWD = "/work/project"
FAKE_BRANCH = "feature-x"
CLAUDE_SESSION = "00000000-0000-4000-8000-00000000c1a0"
COPILOT_SESSION = "00000000-0000-4000-8000-00000000c0b1"
FAKE_WORKFLOW = "example-workflow"

# String values kept as they are, by key: enum-like values, model names, tool names.
KEEP_KEYS = {
    "type",
    "subtype",
    "role",
    "model",
    "modelID",
    "selectedModel",
    "currentModel",
    "newModel",
    "previousModel",
    "tokenType",
    "initiator",
    "agentType",
    "agentName",
    "kind",
    "status",
    "operation",
    "stop_reason",
    "permissionMode",
    "mode",
    "requestShape",
    "executionMode",
    "aiCreditsStatus",
    "contextTier",
    "shutdownType",
    "level",
    "userType",
    "entrypoint",
    "version",
    "copilotVersion",
    "producer",
    "modelSelectionSource",
    "taskModelSource",
    "service_tier",
    "speed",
    "toolName",
    "firstDispatchedModel",
    "explicitModelOverride",
    "pickedEffortModel",
    "effort",
    "reasoningEffort",
    "agent",
    "agent_status",
    "source",
    "modelDisplayName",
    "querySource",
}
# Tool names live under "name" inside tool_use blocks; elsewhere "name" is a title.
TOOL_NAME_PARENT_TYPES = {"tool_use", "server_tool_use"}
# Request IDs drover does not need; secret scanners mistake some of them for API keys.
REDACT_KEYS = {"apiCallId", "requestId", "request_id", "github_request_id", "model_call_id"}
FIXED = {
    "cwd": FAKE_CWD,
    "foreground_cwd": FAKE_CWD,
    "git_root": FAKE_CWD,
    "gitRoot": FAKE_CWD,
    "gitBranch": FAKE_BRANCH,
    "branch": FAKE_BRANCH,
    "workflowName": FAKE_WORKFLOW,
}

ID_RE = re.compile(
    r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|(?:toolu|msg|req|call|srvtoolu)_[A-Za-z0-9]+"
    r"|a[0-9a-f]{16}|w[A-Za-z0-9]+:[pt]\d+|w[A-Za-z0-9]{2,3}|term_[0-9a-f]+|[0-9a-f]{40}"
    r"|wf_[0-9a-f]{8}-[0-9a-f]{3}"
    r")$"
)
TS_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z?$")
NOTE_TAGS = ("task-id", "tool-use-id", "status")


class Scrubber:
    def __init__(self, id_map: dict[str, str]):
        self.id_map = id_map

    def value(self, v, key: str | None, parent: dict | None = None):
        if isinstance(v, dict):
            return {k: self.value(x, k, v) for k, x in v.items()}
        if isinstance(v, list):
            return [self.value(x, key, parent) for x in v]
        if not isinstance(v, str):
            return v
        if v in self.id_map:
            return self.id_map[v]
        for real, fake in self.id_map.items():
            v = v.replace(real, fake)
        if key in FIXED:
            return FIXED[key]
        if key in REDACT_KEYS:
            return REDACTED
        if key in KEEP_KEYS and len(v) <= 80 and "/" not in v and " " not in v.strip():
            return v
        if key == "name" and parent is not None and parent.get("type") in TOOL_NAME_PARENT_TYPES:
            return v
        if ID_RE.match(v) or TS_RE.match(v):
            return v
        return REDACTED


def notification(content: str, scrub: Scrubber) -> str:
    """Keep only the machine-readable tags of a <task-notification>."""
    parts = []
    for tag in NOTE_TAGS:
        m = re.search(rf"<{tag}>(.*?)</{tag}>", content, re.S)
        if m:
            val = scrub.value(m.group(1).strip(), "status" if tag == "status" else None)
            parts.append(f"<{tag}>{val}</{tag}>")
    return "<task-notification>" + "".join(parts) + "</task-notification>"


CLAUDE_TYPES = {"assistant", "user", "ai-title", "queue-operation", "system"}


def scrub_claude_entry(e: dict, scrub: Scrubber) -> dict | None:
    if e.get("type") not in CLAUDE_TYPES:
        return None
    if e.get("type") == "queue-operation":
        out = scrub.value({k: v for k, v in e.items() if k != "content"}, None)
        c = e.get("content")
        if isinstance(c, str) and "<task-notification>" in c:
            out["content"] = notification(c, scrub)
        return out
    return scrub.value(e, None)


def scrub_jsonl(src: Path, dst: Path, fn, scrub: Scrubber) -> int:
    n = 0
    with src.open(errors="replace") as fin, dst.open("w") as fout:
        for line in fin:
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            out = fn(e, scrub)
            if out is not None:
                fout.write(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n")
                n += 1
    return n


# Workflow agent states in the run file ("done", "error") and similar one-word values.
WORD_RE = re.compile(r"^[a-z_]{1,20}$")
# Run file keys whose whole value is dropped: the script, its arguments, output and logs.
RUN_DROP_KEYS = {"script", "scriptPath", "args", "result", "logs", "summary"}


def scrub_run_file(run: dict, scrub: Scrubber) -> dict:
    """A workflow run file: IDs, status, numbers and agent states; no text."""
    out = {k: REDACTED for k in run if k in RUN_DROP_KEYS}
    out |= scrub.value({k: v for k, v in run.items() if k not in RUN_DROP_KEYS}, None)
    if isinstance(run.get("logs"), list):
        out["logs"] = []
    progress = zip(
        run.get("workflowProgress") or [], out.get("workflowProgress") or [], strict=True
    )
    for src, dst in progress:
        state = src.get("state") if isinstance(src, dict) else None
        if isinstance(state, str) and WORD_RE.match(state):
            dst["state"] = state
    return out


def scrub_journal_entry(e: dict, scrub: Scrubber) -> dict:
    """A workflow journal line (launched, started, result, failed), without the result."""
    out = scrub.value({k: v for k, v in e.items() if k != "result"}, None)
    if "result" in e:
        out["result"] = REDACTED
    return out


def claude_workflows(session_dir: Path, out_dir: Path, scrub: Scrubber) -> list[Path]:
    """`workflows/wf_*.json` (run files, not the scripts) and `subagents/workflows/wf_*/`
    (journal, agent meta files and transcripts)."""
    written = []
    for run_file in sorted(session_dir.glob("workflows/wf_*.json")):
        run = json.loads(run_file.read_text())
        if isinstance(run.get("taskId"), str):
            scrub.id_map.setdefault(run["taskId"], run["taskId"])
        dst = out_dir / "workflows" / run_file.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(json.dumps(scrub_run_file(run, scrub), indent=1) + "\n")
        written.append(dst)
    for run_dir in sorted(session_dir.glob("subagents/workflows/wf_*")):
        dst_dir = out_dir / "subagents" / "workflows" / run_dir.name
        dst_dir.mkdir(parents=True, exist_ok=True)
        for src in sorted(run_dir.iterdir()):
            dst = dst_dir / src.name
            if src.name == "journal.jsonl":
                n = scrub_jsonl(src, dst, scrub_journal_entry, scrub)
                print(f"{run_dir.name}/{dst.name}: {n} lines")
            elif src.name.endswith(".meta.json"):
                m = json.loads(src.read_text())
                dst.write_text(json.dumps(scrub.value(m, None), indent=1) + "\n")
            elif src.name.endswith(".jsonl"):
                n = scrub_jsonl(src, dst, scrub_claude_entry, scrub)
                print(f"{run_dir.name}/{dst.name}: {n} entries")
            else:
                continue
            written.append(dst)
    return written


def claude(session_file: Path, out_dir: Path, fake_sid: str = CLAUDE_SESSION) -> list[Path]:
    scrub = Scrubber({session_file.stem: fake_sid})
    out_dir.mkdir(parents=True, exist_ok=True)
    # Workflow task IDs join the ID map first, so the parent's notifications keep them.
    written = claude_workflows(session_file.with_suffix(""), out_dir / fake_sid, scrub)
    dst = out_dir / f"{fake_sid}.jsonl"
    print(f"{dst.name}: {scrub_jsonl(session_file, dst, scrub_claude_entry, scrub)} entries")
    written.append(dst)
    sub_src = session_file.with_suffix("") / "subagents"
    sub_dst = out_dir / fake_sid / "subagents"
    sub_dst.mkdir(parents=True, exist_ok=True)
    for meta in sorted(sub_src.glob("*.meta.json")):
        m = json.loads(meta.read_text())
        (sub_dst / meta.name).write_text(json.dumps(scrub.value(m, None), indent=1) + "\n")
        written.append(sub_dst / meta.name)
        jl = meta.with_name(meta.name.removesuffix(".meta.json") + ".jsonl")
        if jl.exists():
            d = sub_dst / jl.name
            print(f"{d.name}: {scrub_jsonl(jl, d, scrub_claude_entry, scrub)} entries")
            written.append(d)
    return written


COPILOT_TYPES = {
    "session.start",
    "session.model_change",
    "session.usage_record",
    "session.context_changed",
    "session.shutdown",
    "session.error",
    "abort",
    "user.message",
    "assistant.message",
    "assistant.turn_start",
    "assistant.turn_end",
    "tool.execution_start",
    "tool.execution_complete",
}


def scrub_copilot_event(e: dict, scrub: Scrubber) -> dict | None:
    t = e.get("type", "")
    if t not in COPILOT_TYPES and not t.startswith("subagent."):
        return None
    return scrub.value(e, None)


def copilot(session_dir: Path, out_dir: Path) -> list[Path]:
    scrub = Scrubber({session_dir.name: COPILOT_SESSION})
    dst_dir = out_dir / COPILOT_SESSION
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / "events.jsonl"
    n = scrub_jsonl(session_dir / "events.jsonl", dst, scrub_copilot_event, scrub)
    print(f"events.jsonl: {n} events")
    ws = {}
    for line in (session_dir / "workspace.yaml").read_text().splitlines():
        k, _, v = line.partition(":")
        ws[k.strip()] = v.strip()
    keep = ("client_name", "user_named", "summary_count", "fork_count", "created_at", "updated_at")
    lines = [
        f"id: {COPILOT_SESSION}",
        f"cwd: {FAKE_CWD}",
        f"git_root: {FAKE_CWD}",
        f"branch: {FAKE_BRANCH}",
        "name: Example session",
    ]
    lines += [f"{k}: {ws[k]}" for k in keep if k in ws]
    (dst_dir / "workspace.yaml").write_text("\n".join(lines) + "\n")
    return [dst, dst_dir / "workspace.yaml"]


def herdr(snapshot_file: Path, out_file: Path, id_map: dict[str, str]) -> list[Path]:
    snap = json.loads(snapshot_file.read_text())["result"]["snapshot"]
    agents = snap["agents"]
    picked, seen = [], set()
    for a in agents:
        sid = (a.get("agent_session") or {}).get("value")
        if sid in id_map and sid not in seen:
            picked.append(a)
            seen.add(sid)
    others = [a for a in agents if (a.get("agent_session") or {}).get("value") not in id_map]
    picked += others[:3]
    id_map = dict(id_map)
    for n, a in enumerate(others[:3], 1):
        sid = (a.get("agent_session") or {}).get("value")
        if sid:
            id_map[sid] = f"00000000-0000-4000-8000-{n:012d}"
    ws_ids = {a["workspace_id"] for a in picked}
    tab_ids = {a["tab_id"] for a in picked}
    pane_ids = {a["pane_id"] for a in picked}
    scrub = Scrubber(id_map)
    out = {
        "version": snap.get("version"),
        "protocol": snap.get("protocol"),
        "agents": scrub.value(picked, None),
        "workspaces": scrub.value(
            [w for w in snap["workspaces"] if w["workspace_id"] in ws_ids], None
        ),
        "tabs": scrub.value([t for t in snap["tabs"] if t["tab_id"] in tab_ids], None),
        "panes": scrub.value([p for p in snap["panes"] if p["pane_id"] in pane_ids], None),
    }
    for i, w in enumerate(out["workspaces"], 1):
        w["label"] = f"workspace-{i}"
    for t in out["tabs"]:
        t["label"] = "1"
    for a in out["agents"] + out["panes"]:
        for k in ("terminal_title", "terminal_title_stripped"):
            if k in a:
                a[k] = "Example task"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    body = {"id": "cli:api:snapshot", "result": {"snapshot": out}}
    out_file.write_text(json.dumps(body, indent=1) + "\n")
    return [out_file]


def leak_check(paths: list[Path]) -> None:
    needles = {str(Path.home()), getpass.getuser(), os.environ.get("USER", "")} - {""}
    for p in paths:
        text = p.read_text(errors="replace")
        for n in needles:
            if n in text:
                sys.exit(f"LEAK: {n!r} found in {p}")
    print(f"leak check: {len(paths)} files clean")


def main(argv: list[str]) -> None:
    if len(argv) < 3:
        sys.exit(__doc__)
    mode, src, dst = argv[0], Path(argv[1]).expanduser(), Path(argv[2])
    if mode == "claude":
        written = claude(src, dst, *argv[3:4])
    elif mode == "copilot":
        written = copilot(src, dst)
    elif mode == "herdr":
        written = herdr(src, dst, dict(a.split("=", 1) for a in argv[3:]))
    else:
        sys.exit(__doc__)
    leak_check(written)


if __name__ == "__main__":
    main(sys.argv[1:])
