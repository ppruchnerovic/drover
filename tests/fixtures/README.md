# Test fixtures

Scrubbed slices of real session files. They keep structure, IDs, timestamps, model
names, tool names and token numbers. Every other string is `REDACTED`, folders are
`/work/project`, branches `feature-x`. No prompt, output, path, title or name may appear
here; `tools/scrub_fixtures.py` checks for the home path and login name after writing,
and `tests/test_fixtures.py` checks again.

| Path | Source | Contents |
|---|---|---|
| `claude/00000000-0000-4000-8000-00000000c1a0.jsonl` | a Claude Code session | main transcript: 141 entries (assistant, user, system, ai-title, queue-operation) |
| `claude/00000000-…c1a0/subagents/agent-*.jsonl`, `*.meta.json` | its 5 background subagents | `general-purpose`, `requestShape: background` |
| `claude/00000000-0000-4000-8000-00000000c1f0.jsonl` | a Claude Code session that ran a workflow | main transcript: 56 entries, with the `Workflow` tool call and its `async_launched` result (`runId`, `taskId`, `workflowName`) |
| `claude/00000000-…c1f0/subagents/workflows/wf_60f8bd7b-aac/` | its workflow run | `journal.jsonl` (`launched`, `started`, `result`, `failed`) and 7 agents' `agent-*.jsonl` and `*.meta.json` (`agentType: workflow-subagent`) |
| `claude-workflow-end/wf_60f8bd7b-aac.json` | the run file of that run | what Claude Code writes to `<session>/workflows/` when the run ends: `status`, `startTime`, `taskId`, `workflowProgress` with each agent's `state`, `model`, `tokens`, `startedAt`; script, arguments, result and logs dropped |
| `copilot/00000000-0000-4000-8000-00000000c0b1/events.jsonl` | a Copilot CLI session | 147 events: usage records (main and subagent), 2 subagents started/completed, tool calls |
| `copilot/00000000-…c0b1/workspace.yaml` | same session | fake cwd, branch and name; real timestamps |
| `statusline/claude.json` | the statusline payload Claude Code 2.1.341 pipes to its statusline command | session, model, workspace, cost, `context_window` (with `current_usage`), `prompt_cache`, `rate_limits`; paths are `/work/project`, other strings `REDACTED` except model, version and enum values |
| `statusline/copilot.json` | the statusline payload Copilot CLI 1.0.124 pipes to its statusline command, from a new session before its first message | the same kind of fields, `context_window` with the session totals and `current_context_tokens` / `displayed_context_limit` / `current_context_used_percentage` |
| `herdr/snapshot.json` | `herdr api snapshot` | 5 agents; the claude agent (`working`) and the copilot agent (`blocked`) point at the two fixture sessions above |

## Changes made after scrubbing

`tools/fixture_variants.py` edits the Claude fixtures so the subagent states cover every
case. The plain-subagent session had five finished subagents:

- `agent-af556d2874087e283` is **running**: `finished` removed from its meta and its
  task-notification removed from the parent transcript.
- `agent-ad7d64ef125112435` is **failed**: its task-notification status is `failed`.
- The other three are **done**.

The workflow session had one finished run of seven agents (six in a first phase, one in
a second). The variants make it a run in progress:

- The run file moves to `claude-workflow-end/` (outside the session, so the run has not
  ended); tests copy it back to end the run. In it, `a1ec5e83b32b8ad50` has the state
  `error`, the way failures show in real run files (12 locally, all without a journal
  end line).
- The parent's task-notification for the run (`<task-id>w8pqxjttn</task-id>`) and the
  user entry that delivered it are removed.
- `a1d86d3122a0ed4ef` and `a7414327e90b3dc72` are **running**: their journal `result`
  lines are removed.
- `a1ec5e83b32b8ad50` is **failed**: its `result` line becomes a `failed` line (the
  only real one has `type`, `key` and `agentId`).
- The other four are **done**.

No herdr agent in `snapshot.json` points at the workflow session; tests that need one
point the idle agent `wGH:p1` at it (`conftest.with_workflow_agent`).

The Copilot fixture has no `subagent.failed` event (only 2 exist locally). Tests for that
case append one with the shape documented in `PLAN.md`.

The Copilot fixture was scrubbed before `newModel` and `previousModel` were on the
scrubber's allowlist, so its `session.model_change` events say `REDACTED`. That is
harmless (usage records after them name the model); tests that need a model change
append one. A regenerated fixture keeps the real model IDs.

The herdr statuses `working` and `blocked` were set on the two fixture agents before
scrubbing; the other three agents keep their real status.

## Regenerating

```bash
python3 -I tools/scrub_fixtures.py claude  ~/.claude/projects/<slug>/<sid>.jsonl tests/fixtures/claude
python3 -I tools/scrub_fixtures.py claude  ~/.claude/projects/<slug>/<wf-sid>.jsonl tests/fixtures/claude \
  00000000-0000-4000-8000-00000000c1f0
python3 -I tools/fixture_variants.py tests/fixtures/claude
python3 -I tools/scrub_fixtures.py copilot ~/.copilot/session-state/<id> tests/fixtures/copilot
herdr api snapshot > /tmp/snap.json   # then point one claude and one copilot agent at the sessions
python3 -I tools/scrub_fixtures.py herdr /tmp/snap.json tests/fixtures/herdr/snapshot.json \
  <claude-sid>=00000000-0000-4000-8000-00000000c1a0 <copilot-id>=00000000-0000-4000-8000-00000000c0b1
```

The variant script expects the subagent, run and task IDs listed above; update it if
you pick another source session. For workflow runs the scrubber keeps run IDs
(`wf_…`), task IDs, agent states and numbers; the run file's script, arguments, result,
summary and logs, and each journal line's result, are dropped, and the workflow name is
`example-workflow`.
