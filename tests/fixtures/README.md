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
| `copilot/00000000-0000-4000-8000-00000000c0b1/events.jsonl` | a Copilot CLI session | 147 events: usage records (main and subagent), 2 subagents started/completed, tool calls |
| `copilot/00000000-…c0b1/workspace.yaml` | same session | fake cwd, branch and name; real timestamps |
| `herdr/snapshot.json` | `herdr api snapshot` | 5 agents; the claude agent (`working`) and the copilot agent (`blocked`) point at the two fixture sessions above |

## Changes made after scrubbing

`tools/fixture_variants.py` edits the Claude fixture so the subagent states cover every
case (the source session had five finished subagents):

- `agent-af556d2874087e283` is **running**: `finished` removed from its meta and its
  task-notification removed from the parent transcript.
- `agent-ad7d64ef125112435` is **failed**: its task-notification status is `failed`.
- The other three are **done**.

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
python3 -I tools/fixture_variants.py tests/fixtures/claude
python3 -I tools/scrub_fixtures.py copilot ~/.copilot/session-state/<id> tests/fixtures/copilot
herdr api snapshot > /tmp/snap.json   # then point one claude and one copilot agent at the sessions
python3 -I tools/scrub_fixtures.py herdr /tmp/snap.json tests/fixtures/herdr/snapshot.json \
  <claude-sid>=00000000-0000-4000-8000-00000000c1a0 <copilot-id>=00000000-0000-4000-8000-00000000c0b1
```

The variant script expects the subagent IDs listed above; update it if you pick
another source session.
