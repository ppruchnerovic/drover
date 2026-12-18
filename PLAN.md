# drover: phase 1 plan

A drover drives a herd. `drover` is a Textual TUI that shows what the coding agents in
your herdr session are doing. It is built for running agents: what they are working on,
how full their context window is, and which subagents they have started. Idle agents
are collapsed out of the way.

Phase 1 covers **herdr + Claude Code + Copilot CLI**. Those two agents account for every
agent in the current herdr session (21 Claude, 23 Copilot on 2026-12-09).

## Goals

1. One screen that lists agents that need attention first (blocked, working, done but
   unseen) and folds idle agents into a single count line.
2. For each agent: status, time in status, project and branch, model, context-window
   usage as a bar and %, running/total subagents, current activity (last tool call or
   prompt title).
3. A detail panel for the selected agent: subagent tree with description, type, model,
   state, tokens, and the last few tool calls.
4. Enter jumps to the agent's herdr pane.
5. Runs as a herdr plugin pane (a split, or a popup on a key) and as a plain `drover`
   command.
6. `drover snapshot --json` prints the same data, for scripting and for the later web view.

## Non-goals for phase 1

- Codex, OpenCode, agy (phase 2; the adapter interface must allow them).
- Agents running outside herdr (phase 2: discovery from recent session files and
  `claude agents --json`).
- Cost, history, digests (phase 3). Phase 1 shows tokens, not money.
- Web view (phase 3, via `textual serve`, which needs no extra code if the app avoids
  terminal-only features).
- Sending prompts or keys to agents. drover is read-only apart from `agent focus`.

## Architecture

```
herdr (socket / CLI) ──► HerdrSource ──┐
                                        ├─► Collector ──► AgentRow[] ──► Textual app
~/.claude/projects ──► ClaudeAdapter ──┤                          └──► snapshot --json
~/.copilot/session-state ► CopilotAdapter
```

- **HerdrSource** says which agents are live and gives status, pane, workspace, tab,
  cwd, terminal title, and agent session ID. `herdr api snapshot` as a subprocess
  (simple, already JSON) every 5 s, plus `events.subscribe` on the API socket (step 7,
  built) so that status changes show at once: every event asks for a snapshot. The
  poll stays: herdr sends no events for what working agents write to their session
  files. (Checked: `agent_session_path` exists only in the request schema that agent
  integrations use to report to herdr; the snapshot does not contain it, so drover finds
  session files from the session ID as described below.)
- **Adapters** (one per agent kind) take a herdr session ID and return details. They
  read session files incrementally: remember the byte offset per file, and on the
  first read only parse the tail (last ~2 MB) to rebuild state, since some
  transcripts are large. Interface (`adapters/base.py`, step 3):
  `Adapter.read(session_id, now=None) -> SessionDetails | None`, one instance per kind
  kept for the app's life, never raises (errors are logged and give None);
  `forget(session_id)` drops state for sessions that went away. `SessionDetails` (in
  `model.py`) holds the adapter's half of `AgentRow`: title, cwd, branch, model,
  context, subagents, activity, recent_tools, updated_at. `jsonl.JsonlTail` does the
  offset/tail reading for every adapter.
- **Collector** (`collector.py`, built) merges the herdr data with adapter details
  into `AgentRow` objects, sorted for display. Adapter values win where they exist
  (cwd, title), herdr's fill the gaps; kinds without an adapter and sessions without
  files get herdr-only rows, and an adapter that raises affects only its own row.
  Adapters already re-read only files whose size or mtime changed, so the collector
  calls them on every refresh for non-idle agents and every `[refresh] idle_seconds`
  (30 s) for idle ones, plus once when an agent's status changes. Sessions and panes
  that leave the snapshot are forgotten (`Adapter.forget`). Measured 2026-12-10 with 46
  live agents: `drover snapshot` takes 0.37-0.50 s wall for the whole process (Python
  start, herdr 12 ms, first adapter reads 375 ms); a later refresh ~6 ms.

### Data model (`model.py`)

```python
@dataclass
class ContextUsage:
    used_tokens: int
    window_tokens: int | None   # None = unknown model; show tokens without %
    exact: bool                 # False = estimated from usage + window table

@dataclass
class Subagent:
    id: str
    name: str                   # display name / description
    agent_type: str
    model: str | None
    state: Literal["running", "done", "failed", "unknown"]
    tokens: int | None
    started_at: datetime | None
    workflow: str | None        # ID of the workflow run that started it (Claude)

@dataclass
class WorkflowRun:              # Claude workflow run; its agents are in subagents
    id: str                     # wf_<id>
    name: str                   # workflow name, else the run ID
    state: Literal["running", "done", "failed", "unknown"]
    started_at: datetime | None

@dataclass
class AgentRow:
    kind: str                   # "claude" | "copilot" | ...
    pane_id: str
    workspace: str              # herdr workspace label
    tab: str                    # herdr tab label
    status: str                 # herdr: working|blocked|done|idle|unknown
    status_since: datetime | None
    status_since_at_least: bool # status was set before drover first saw it ("≥")
    cwd: str
    branch: str | None
    title: str                  # terminal_title_stripped or session name
    model: str | None
    context: ContextUsage | None
    subagents: list[Subagent]   # plain and workflow agents
    activity: str | None        # e.g. "Bash: pytest -q", "Edit src/app.py"
    recent_tools: list[str]
    session_id: str | None
    updated_at: datetime | None # last write to the session file
    focused: bool               # herdr's focused pane
    workflows: list[WorkflowRun]
```

herdr has no per-agent name, so the first draft's `herdr_name` was dropped.

## Data sources (checked against files on this machine on 2026-12-09)

### herdr

- `herdr api snapshot` → `result.snapshot.agents[]` with `agent`, `agent_status`,
  `pane_id`, `tab_id`, `workspace_id`, `cwd`, `foreground_cwd`,
  `terminal_title_stripped`, `focused`, `state_change_seq`,
  `agent_session.{kind,value}`. Workspaces and tabs give names.
- For all 44 live Claude and Copilot agents, `agent_session.value` matched an
  on-disk session.
- Status time: herdr gives sequence numbers, not timestamps. drover records when it
  first sees each status change and shows "≥ <time since drover first saw it>" for
  statuses that were already set then (at startup, or for a pane that appears later).
  A change is a different `agent_status` or a new `state_change_seq`. That field is
  undocumented in the API schema; on 2026-12-10 it behaved as a global counter that
  moves only on status changes (unchanged across snapshots while statuses held), so a
  new value with the same status means the status changed and came back between two
  refreshes. `completion_seq` ("the current idle transition completed work") is not
  used yet.
- Jump: `herdr agent focus <pane_id>`.
- Events (checked 2026-12-10, herdr 0.9.5, protocol 22): the API socket is
  `$HERDR_SOCKET_PATH` (set in herdr panes), else `~/.config/herdr/herdr.sock` for the
  default session (named sessions: `~/.config/herdr/sessions/<name>/herdr.sock`). It
  takes one JSON request line and closes the connection after one response line, except
  for `events.subscribe`, which answers `{"type": "subscription_started"}` and then
  writes one `{"event", "data"}` line per event. `pane.agent_status_changed` needs a
  `pane_id` (without one herdr refuses the whole request), so drover subscribes it once
  per agent pane, plus `pane.created|closed|exited|agent_detected`,
  `tab.created|closed|renamed` and `workspace.created|closed|renamed` for all panes, and
  subscribes again when the agent panes change. Status events arrive named as subscribed
  (`data`: `pane_id`, `workspace_id`, `agent`, `agent_status`); the others arrive with
  underscores (`pane_created`, `pane_agent_detected`, …) and the full pane, tab or
  workspace in `data`. drover does not use the event data, only that something changed.
  A new agent pane gets no status events until the resubscription that its
  `pane_agent_detected` causes; `pane_updated` (title, cwd, status of any pane) and
  `pane_focused` fire often and are not subscribed.

### Claude Code

- Transcript: `~/.claude/projects/<slug>/<session_id>.jsonl`. Find it with a glob on the
  session ID; don't rebuild the slug from cwd.
- Main thread: entries whose `isSidechain` is `false` or missing. Entry types seen:
  `assistant`, `user`, `system`, `attachment`, `queue-operation`, `ai-title`,
  `last-prompt`, `mode`, `permission-mode`, `api-request*`, `data-flow-records` and
  others; ignore everything not listed in this section.
- Model: `message.model` of the last assistant entry, skipping `<synthetic>`.
- Context used: the `message.usage` of the last main-thread assistant entry,
  `input_tokens + cache_creation_input_tokens + cache_read_input_tokens`. This is the
  same formula `/context` uses, applied by `drover statusline` to the statusline payload
  (checked 2026-12-10 against 23 live statuslines: largest difference 0.5 points, the
  statusline's rounding). A `system`
  entry with `subtype: compact_boundary` after it replaces the value with
  `compactMetadata.postTokens` until the next assistant entry. One API response is written as
  several assistant entries (one per content block) with the same `message.id` and the
  same `usage`, so dedupe by `message.id` before summing anything.
- Title: the latest `ai-title` entry (`aiTitle`); fall back to herdr's terminal title.
- Window size (checked): not in the transcript. `api-request` entries carry
  `params.model` (e.g. `claude-opus-5-5`, no `[1m]` suffix) and `betas`, but no
  context-window size or 1M beta. So: model → window table (`windows.toml`,
  user-overridable), marked as estimated, until step 8 gives the exact value. Live
  statuslines on 2026-12-10 show a 1M window for Opus 5.5, Fable 5.1 and Fable 5.2.
- Exact context (optional, step 8, built): Claude Code passes its statusline command
  `context_window.context_window_size`, `used_percentage` and `current_usage` (null
  before the first API response). `drover statusline claude` (see "Statusline writer"
  below) writes them to `~/.cache/drover/claude/<session_id>.json` (`$XDG_CACHE_HOME`
  respected) with `session_id`, `model` (`model.id`), `context_window_size`,
  `used_percentage`, `tokens` (same formula as above, null before the first API
  response) and `ts` (epoch seconds) on every refresh (every 15 s with
  `refreshInterval: 15`, also while idle). drover uses it, marked exact, when `ts` is
  under 60 s old and `context_window_size` and `tokens` are integers; otherwise it
  estimates. Opt-in: making `drover statusline` the statusline command. First checked
  live on 2026-12-10 with an earlier shell writer of the same format: exact, 0.2 points
  from the statusline.
- Cache pruning (drover-yjc.11, built; both kinds): neither statusline deletes its files
  (one per session, 161-164 bytes), and they must stay fast, so drover prunes both
  directories at startup (`prune_statusline_caches`, called by the TUI's `run()` and by
  `drover snapshot`). Rules: in `$XDG_CACHE_HOME/drover/{claude,copilot}/` only (not
  below), delete regular files named `<session_id>.json` (not starting with `.`) whose
  mtime is more than 7 days old (`PRUNE_AFTER`, not configurable: a file is only used
  while under 60 s old, and a live statusline rewrites it every 15 s). Never deleted:
  directories, symlinks, other names, and the writers' temp files (`.<sid>.<random>`
  from `mkstemp` in `drover statusline`; the README asks other writers to start theirs
  with `.` too). A file being written is safe: the writer writes the temp file and
  renames it over the `.json`, so a `.json` is never partial, and its lstat is taken
  right before the unlink. A missing directory deletes
  nothing silently; any other `OSError` is logged once per directory (a warning: stderr
  for `snapshot`, the Textual log for the TUI) and skipped, and nothing raises. Found on
  2026-12-10: 40 Claude and 29 Copilot files, all under a day old (the opt-in is from
  that day), no temp files or directories. Cost: scanning the real directories 0.07-0.09
  ms; a synthetic directory of 3,000 files, half of them old, 48 ms to delete 1,500
  (10,000: 123 ms), then 6 ms with nothing to delete; `drover snapshot` wall time 0.53-0.67
  s before and 0.53-0.64 s after (8 runs each, no difference).
- Subagents: `<session_id>/subagents/agent-<id>.jsonl` plus `agent-<id>.meta.json`
  (`agentType`, `description`, `model` (often missing), `requestShape`
  `background|foreground`, `spawnDepth`, `toolUseId`, `finished`). Subagent tokens: last
  `usage` in its jsonl, deduped by `message.id`.
- Subagent state (checked on 1,039 local subagents): `finished: true` is written when a
  subagent ends; it is **absent** (never `false`) while it runs, and also when it was
  killed or its session died (8 such cases since the flag appeared on 2026-10-15). For
  background subagents the parent transcript gets a `queue-operation` entry whose
  `content` is a `<task-notification>` with `<task-id>` (the agent ID), `<tool-use-id>`
  and `<status>` `completed` or `failed` (378 / 36 locally). Rechecked 2026-12-10 over
  all local transcripts: statuses are `completed`, `failed`, `killed` and `stopped`
  (6971 / 418 / 44 / 6), and the same notification also appears as the string content
  of a main-thread `user` message (read both). Rules: `failed` if the notification says
  failed, killed or stopped; `done` if `finished` is true or the notification says
  completed; `running` if `finished` is absent and the subagent jsonl changed in the
  last 30 minutes (`[subagents] stale_minutes` in the config); otherwise `unknown`
  (stale: killed or the session ended).
- Workflow runs (drover-yjc.10, checked 2026-12-10 on all 56 local runs, 880 agents in
  25 sessions; all 56 ended `completed`, none was killed or still running):
  - Files: `<session_id>/subagents/workflows/wf_<id>/` holds `journal.jsonl` and
    `agent-<id>.{jsonl,meta.json}` per agent; `<session_id>/workflows/wf_<id>.json` is
    the run file, written when the run ends (never older than its journal). Not read:
    `<session_id>/workflows/scripts/` (the scripts).
  - Start: the parent's `Workflow` tool call gets a `toolUseResult` with `status:
    async_launched`, `runId` (= the folder name), `taskId` (9 characters, not the run
    ID) and `workflowName`. End: a `<task-notification>` for the `taskId` (all
    `completed` locally), like a background subagent's.
  - Journal lines: `launched` (no other key; the first line of 51 runs), then per agent
    `started` (`agentId`, `key`, and on newer runs `label` and `phase`) and `result`
    (`agentId`, `key`, `result`: the agent's output). Only one `failed` line exists
    (`type`, `key`, `agentId`); that agent is `done` in its run file.
  - Agent meta files: `agentType` is always `workflow-subagent`; no `finished`, no
    `toolUseId`; `description` and `workflowPhase` (356 newer agents) equal the journal's
    `label` and `phase`; `model` is an alias (`sonnet`) on 50.
  - Run file: `status`, `taskId`, `workflowName`, `startTime` (epoch ms), `agentCount`,
    `durationMs`, `totalTokens` and `workflowProgress`: `workflow_phase` entries and one
    `workflow_agent` entry per agent with `agentId`, `label`, `state` (`done` 765,
    `error` 12), `model` (full ID), `tokens`, `startedAt` (epoch ms). Its `tokens` equals
    the agent's last context (input + cache creation + cache read) within 3 % (median
    ratio 1.00 over 771 agents), and `startedAt` the transcript's first timestamp within
    2 s for 761 of 771. The 12 `error` agents have no journal end line. One run of 210
    agents lists only 108 in `workflowProgress` (= its `agentCount`); of the other 102,
    76 have a journal `result` and 26 nothing.
  - Rules (`workflow_agent_state`): the run file's state when it has the agent (`done`;
    `error`, `failed`, `killed`, `stopped` → failed); else the journal end (`result` →
    done, `failed` → failed); else, if the run has ended (run file, or the task
    notification), unknown, or failed when it ended `failed`, `killed` or `stopped`;
    else running if the agent's transcript (or, before that exists, the journal) changed
    in the last `stale_minutes`, otherwise unknown. A run is running until it ends
    (while its journal or an agent is fresh, else unknown), then done (`completed`) or
    failed. Name: the run file's `workflowName`, else the launch result's, else the run
    ID. Over all local runs: 841 done, 12 failed, 27 unknown, which equals a count
    straight from the journals and run files.
  - Reading: runs are listed again only when `subagents/workflows/` changes; the
    journal is read incrementally. Agents of a running run are read like plain
    subagents (model, tokens, start), from the last 256 KB of their transcript (enough
    for the last usage of all 880 agents; 128 KB misses 14), until their journal end
    line. Once the run file exists its `workflowProgress` gives model, tokens and start,
    and the agent transcripts are not opened (agents it does not list are read once).
  - Cost (2026-12-10, the session with the largest run, 210 + 10 agents, 23 MB of agent
    transcripts): before, the first read took 7-9 ms and a read with nothing changed
    0.03-0.05 ms, listing 2 of 222 subagents; after, 40-58 ms (the 102 agents missing
    from the run file are read once) and 0.4-0.5 ms, listing all 222. All 25 sessions
    with runs: 439 ms on the first pass, 4.2 ms after.
  - Checked live 2026-12-10 with a 3-agent run in a live session: while it ran, `drover
    snapshot --json` showed the run `running` under its launch name with 2 agents
    running and 1 done, and no run file existed yet. After it ended (7 s), the run file
    (`completed`, same `taskId` as the task-notification) was there and drover showed
    the run `done`, 0/3 running, 3 done, with the run file's tokens; the detail panel
    showed one `✓ workflow` line with "0 running / 3 · 3 done".
- Activity: last `tool_use` block in the main thread → `"<name>: <short input>"`
  (Bash command, file path relative to cwd, Agent description), truncated to 80
  characters. Recent tools: the last 5.
- Cost (measured 2026-12-10): the first read of the largest local transcript (40 MB,
  26 subagents) takes ~90 ms, of which the 2 MB transcript tail is ~2 ms and the rest
  the subagent files; a read with nothing changed takes 0.2 ms. All 23 live Claude
  sessions: 193 ms on the first pass, 0.6 ms after.

### Copilot CLI

- Session dir: `~/.copilot/session-state/<session_id>/`.
- `workspace.yaml`: `cwd`, `git_root`, `branch`, `name` (session title), `updated_at`. A
  flat `key: value` file; drover reads its top-level scalars without a YAML library.
  `updated_at` lags (months behind on some live sessions), so cwd and branch come from
  the events when they have them.
- `events.jsonl` events used. Every event's first key is `type`; subagent events have a
  top-level `agentId`, main-agent events have none. Everything except the subagent list
  uses main-agent events only.
  - `session.usage_record` → `data.usage.model` and
    `copilotUsage.tokenDetails[]` (`tokenType` input / cache_read / cache_write /
    output). Context used = input + cache_read + cache_write of the last main-agent
    call (`inputTokens` is the same sum, used when the split is missing). Checked on
    4,740 records: subagent records have a top-level `agentId`, and
    `initiator: "sub-agent"`; main-agent records have no `agentId` and `initiator`
    `user` or `agent`. Use the absence of `agentId`. Main records also carry
    `maxPromptTokens`, the prompt limit of that call (952,000 for claude-opus-5.5 on the
    long_context tier, 200,000 otherwise).
  - Model: the latest of `session.start` / `session.resume` `selectedModel`,
    `session.model_change` `newModel` (main agent only; subagents get their own) and the
    usage record's `model`. The usage record wins when it is newer: it is the model that
    answered, which can be a fallback (32 records said `claude-opus-4.8` after a switch
    to `claude-opus-5.5`).
  - `session.compaction_complete` → `postCompactionTokens` replaces the context until the
    next call (checked: the next call is 3-10k above it).
  - `subagent.started` (`agentId`, `toolCallId`, `agentDisplayName`, `agentDescription`,
    `agentType`, `model`, `executionMode`) and `subagent.completed` (`totalTokens`,
    `totalToolCalls`, `durationMs`). Failures are `subagent.failed` (data keys
    `agentDisplayName`, `agentName`, `error`, `model`, `toolCallId`; top-level `agentId`),
    rare: 2 in all local sessions, none in the fixture. Match by `toolCallId`. Running =
    started without a matching completed or failed. Also seen: `subagent.configured` and
    `subagent.selected` (no state change).
  - Subagent name: `agentDescription` describes the agent type, not the task. The
    `description` argument of the main agent's `task` tool call with the same
    `toolCallId` does (632 of 970 local subagents have one); others show
    `agentDisplayName`. Tokens: the context of the subagent's last usage record, else
    `totalTokens`.
  - Subagent state (checked on all 970 local subagents): a subagent can get follow-up
    turns after `subagent.completed` (via `write_agent` / `read_agent`, 34 cases), and
    those often end without a second `completed`. So a subagent `assistant.turn_start`
    after its end reopens it, and its next `assistant.turn_end` ends it again (its next
    turn starts within milliseconds when it has more to do). Without an end it is
    running while its events are fresher than `[subagents] stale_minutes`, else
    unknown; a `session.shutdown` makes open subagents unknown. Result over all local
    sessions: 950 done, 2 failed, 18 unknown.
  - `tool.execution_start` (main agent) → activity and recent tools.
  - `session.start` / `session.resume` `context` and `session.context_changed` → cwd and
    branch.
- First read: like Claude, only the last 2 MB are parsed. Subagent events and session
  context before that are picked up by a byte-level scan of the skipped part that parses
  only lines whose `type` matters (`subagent.*`, `session.start|resume|context_changed|
  model_change|shutdown`, subagent turn starts, `task` tool calls). Without it, 6 of the
  23 live sessions (2.3-9.6 MB) showed 0 subagents instead of 1-7. Cost (2026-12-10):
  all 23 live sessions 159 ms on the first pass, 0.5 ms after; the largest file
  (9.6 MB) 17 ms.
- Window size: `windows.toml` `[copilot]` (Copilot model IDs use dots,
  `claude-opus-5.5`). On the `long_context` tier (`contextTier` on `session.start`,
  `session.resume`, `session.model_change`) the table gives the window Copilot shows:
  1M for claude-opus-5.5, checked against 63 live Copilot statuslines, whose
  `displayed_context_limit` is 1,000,000 even where the last call's `maxPromptTokens` was
  200,000. On other tiers, or for a model not in the table, the window is the last
  `maxPromptTokens`. Marked estimated. Checked live on 2026-12-10
  (`tools/check_copilot_context.py`): 23 of 23 agents within 1.3 points of their
  statusline, drover slightly low (the CLI counts the latest tool output before it is
  sent). The exact context below replaces this estimate when it is on.
- Not a window source: `max_context_window_tokens` in `model.*` events (in 3,299 events,
  not once as first noted). It is the model's capacity, not the session's limit
  (claude-opus-5.5 reports 1,000,000 with a 200,000 prompt limit), and many of those
  events are for helper models (`gpt-4o-mini`, `gpt-5.4-nano`). `session.shutdown` has
  `currentTokens` (plus system / conversation / tool-definition splits), but only at the
  end of a session.
- Exact context (optional, step 10, built): Copilot CLI passes its statusline command
  `context_window.current_context_tokens`, `displayed_context_limit` and
  `current_context_used_percentage` (the numbers it shows; `context_window_size` and
  `used_percentage` in that payload are session totals, not the window).
  `drover statusline copilot` writes them to `~/.cache/drover/copilot/<session_id>.json`
  (`$XDG_CACHE_HOME` respected) with the same fields as the Claude cache: `session_id`,
  `model` (`model.id`), `context_window_size` (`displayed_context_limit`),
  `used_percentage`, `tokens` (`current_context_tokens`; null when the payload lacks a
  field) and `ts`, on every refresh (every 15 s with `refreshInterval: 15`, also while
  idle). drover reads it with the same code as Claude's (`statusline_cache.py`): exact
  when `ts` is under 60 s old and `context_window_size` and `tokens` are integers, else
  the estimate above. First checked 2026-12-10 with an earlier shell writer of the same
  format: 27 sessions wrote their file within one refresh (1-15 s old, no temp files
  left), and `tools/check_copilot_context.py` showed 23 of 23 agents exact, largest
  difference 0.5 points from the statusline text (whole percent; before: all estimated,
  1.3).
  drover prunes this directory with the Claude one (see "Cache pruning" there).
- Before the first message (drover-col.8, checked 2026-12-11, not built): a new session
  has its cache file (with `model`, 23,654 tokens of 1,000,000) and a `workspace.yaml`
  (`cwd`, `git_root`, `branch`, no `name` yet) from the start, but no `events.jsonl`, and
  herdr has no `agent_session` for its pane. herdr's Copilot integration reports the
  session ID from Copilot's `SessionStart` hook, and Copilot fires that hook only with
  the first message, when it also writes `events.jsonl` (the ID was in herdr's snapshot
  within ~1 s of the message, `events.jsonl` already there). So until the first message
  drover lists the pane with what herdr knows (project, no model or context), and an
  adapter-only fallback to the cache file would never run. Not built: the gain (model and
  ~2 % context of a session that has done nothing yet, for about a second's head start
  over the normal path) does not pay for the only route found, matching the pane to its
  session without herdr: `pane.process_info` gives the Copilot process's pid and the
  session dir holds `inuse.<pid>.lock` (one more undocumented detail, a herdr call per
  such pane, pid reuse). If Copilot ever fires `SessionStart` at startup, herdr reports
  the ID at once and the adapter needs only a fallback to the cache file when
  `events.jsonl` is missing.
- Checked: `~/.copilot/session-store.db` is not a better source. Its `sessions` table
  lagged ~25 minutes behind live sessions and `assistant_usage_events` was empty. The
  per-session `session.db` holds only workflow/factory tables. Use `events.jsonl`.

### Statusline writer (`drover statusline`, step 13)

`drover statusline <claude|copilot> [-- CMD...]` is the statusline command of Claude
Code (`~/.claude/settings.json` `statusLine`) or Copilot CLI (`~/.copilot/settings.json`
`statusLine`), wrapping the user's own statusline CMD (`src/drover/statusline.py`).

- Reads the payload on stdin (not when stdin is a TTY), writes the cache file, then runs
  CMD with the same stdin bytes, stdout and stderr inherited, and returns its exit code
  (128+N when signal N killed it; 127 when CMD is not found, 126 when it cannot run,
  each with one short stderr line). Without CMD it prints `<model> · <pct>%`.
- Arguments are split at the first `--` by hand: argparse `REMAINDER` would keep the
  `--` and take CMD's options for drover's.
- Fields per kind: see steps 8 and 10 above; `model` is an object in both payloads,
  the file stores `model.id`. Values of the wrong type are written as null.
- `session_id` must match the adapters' pattern (`^[A-Za-z0-9][A-Za-z0-9_-]*$`, tested
  equal) and be at most 128 characters, else no file: the ID becomes a file name.
- Write: cache dir created 0700, `mkstemp` in it (0600, prefix `.<sid>.`), `os.replace`
  to `<sid>.json`, temp file removed on any exception. Every cache error is swallowed:
  drover never breaks the statusline.
- Using the wrapper is the opt-in (it creates the directory). Other writers may write
  the same format (documented in the README).
- Speed: `drover.cli` hands over to `drover.statusline` before importing anything else
  (collector, herdr, Textual: importing them costs ~50 ms), and `statusline.py` uses
  only the standard library.
- Checked live on 2026-12-10 (Claude Code 2.1.341, Copilot CLI 1.0.124), with the
  earlier shell writer turned off inside the wrapped statusline, so every fresh file
  came from `drover statusline`. Claude Code picks up a changed `statusLine` at once:
  within 50 s 24 sessions' files were rewritten, no temp files left, and
  `tools/check_claude_context.py` showed 22 of 22 agents exact (the estimate within 0.0
  points). Copilot CLI reads `statusLine` only when a session starts: a new session's
  first draw wrote its file (23,648 tokens of a 1,000,000 window, 2 %, before its first
  message; the payload's session totals were 0 then). drover shows a Copilot session's
  details only from its first message on, when herdr learns its session ID (see "Before
  the first message" in the Copilot section); after one message drover showed that
  session exact (25,842 tokens of 1,000,000, the cache file's numbers).
  Wrapped output was byte-identical to the direct output (5 of 5 runs per CLI, same
  exit code). Time added per refresh (median of 40 runs, real payload and real
  statusline script): Claude 33 ms (65 -> 98 ms), Copilot 42 ms (51 -> 92 ms); with
  `true` as CMD the wrapper takes 34 ms, of which ~11 ms is Python startup and ~22 ms
  imports.

## UI

```
drover  ● 1 working  ▲ 0 blocked  ✓ 1 done  · 42 idle                    12:04:31
──────────────────────────────────────────────────────────────────────────────────
 ST  AGENT    PROJECT / BRANCH            MODEL      CONTEXT          SUB  FOR    ACTIVITY
 ●   claude   ai-talks-universe  main     opus-5.5   ████████░░  81%  2/5  4m12   Agent: Transcript research…
 ✓   claude   drover  feat/statusline     opus-5.5   ███░░░░░░░  28%  0/2  ≥9m    —
 ·   42 idle  (i to show)
──────────────────────────────────────────────────────────────────────────────────
 ai-talks-universe · "Beads tasks list status" · pane w8M:p1
 Subagents
   ● general-purpose  Transcript research: devoxx, ndc…   opus-5.5   38k tok  2m01
   ✓ Explore          Find talk index files              haiku-5.5   12k tok
 Recent tools: Agent: … | Read talks/index.md | Bash: rg -l transcript …
```

Built in `src/drover/ui/` (step 6); what the sketch does not show:

- Sorting: blocked, working, done (unseen), unknown, idle; within a group, longest in
  state first (the collector's order).
- Idle agents fold into one line, which stays above them as a heading when `i` shows
  them. The cursor stays on its agent when rows move or the table is refolded.
- Context bar colours: green < 60 %, yellow < 85 %, red from there. Thresholds in
  config (`[context] yellow_percent`, `red_percent`). Estimated values get a `~` before
  the %; an unknown window shows the tokens only.
- Keys: `enter` focus pane (on the fold line: show/hide idle), `i` show/hide idle, `/`
  filter, `space` toggle detail panel, `r` refresh now including idle agents, `q` quit
  (with `--popup`: `enter` also quits after the focus, and `esc` quits once no filter
  is shown, see "Packaging and herdr plugin"),
  `j`/`k` as down/up.
- Filter: `/` opens a one-line box; every word must be in the row's kind, status, cwd,
  branch, title, model, workspace, tab, pane ID or activity. `enter` keeps the filter
  and returns to the table, `esc` clears it. Idle agents that match stay folded.
- Width: the project and activity columns share what the other columns leave and are
  cut with `…`; the table never scrolls sideways. The table takes the first of three
  layouts in which the project column keeps its minimum (16, the header, in the wide
  one; 11, the fold line's "(i to show)", in the narrow ones) and the activity 8:
  - wide, as in the sketch, from about 85 columns;
  - no MODEL (the detail panel still has it), a 5-cell context bar (`█░░░░  81%`) and
    the header `PROJECT`, down to about 65 columns;
  - the context as a right-aligned % only, header `CTX`, down to about 60 columns.

  The thresholds depend on the values (an agent kind of 7 letters, `10/12` subagents
  and `≥12m05` give 87 / 65 / 59; the fixture is wide from 81 and needs only the
  second layout down to 60). Narrower than the last layout, the right edge of the
  activity is cut off. The other columns are always whole; this is checked at every
  width from 60 to 84 in `test_ui.py`, and by eye in herdr panes of 60-100 columns
  (drover-yjc.13).
- Detail panel: a line for where the agent is (project, branch, title, workspace / tab,
  pane), one for its state (status and time, kind, model, context in tokens, time since
  the last write), then the subagents (running first, then failed, unknown, done; at
  most 6 lines and a "+ N more" count) and the recent tools on one line, newest first so
  that a narrow panel cuts off the oldest. Plain subagents are a flat list: the session
  files do not say which subagent started which. A Claude workflow run is one line
  among them (`workflow`, its name, `R running / T` and its done, failed and unknown
  counts, sorted by the run's own state), with its agents that are not done indented
  under it; its done agents are only counted. The 6-line cap counts run lines too, and
  "+ N more" counts the agents whose line did not fit (all agents of a run whose line
  did not fit). A run can have hundreds of agents, so a flat list would show six
  identical `workflow-subagent` lines and "+ 200 more" without saying which run they
  belong to or how far it is. The header and the SUB column count every agent, plain and
  workflow alike. On the fold line it counts the idle agents per kind.
- Data: `Collector.refresh()` every `[refresh] poll_seconds` (5 s) in a thread, so the
  first screen is drawn before the data is there; the clock and the times are redrawn
  every second from the rows in memory. When herdr cannot be reached, a line under the
  summary says so and the last rows stay; the next poll tries again.
- Events: a worker keeps the herdr event subscription and asks for a refresh on every
  event (a refresh asked for during one runs right after it). When the stream ends
  (herdr stopped), drover refreshes at once to show the error and subscribes again
  after the next successful poll (or every `poll_seconds`). While it is not subscribed,
  the clock reads "polling". Measured 2026-12-10 with `tools/check_herdr_events.py` (a
  throwaway herdr session, statuses set with `pane.report_agent`): a status change shows
  after 14-85 ms (median 41 ms over 20 changes) with events, 3.3-4.5 s with the poll
  only. After a SIGKILL of the herdr server drover kept running and showed the error
  after 9-11 ms; once the server was back it showed the new agent and was subscribed
  again within one poll (1.8 and 2.5 s in two runs). Against the live session (47 agents) it is subscribed 0.9 s after start.
- An untested herdr protocol shows a warning line under the summary (`drover snapshot`:
  on stderr) and drover keeps going; only a snapshot it cannot parse is an error.
- Log records go to Textual's devtools console, not to the terminal.
- No mouse-only or terminal-only features, so `textual serve` works (checked, see
  below).
- Measured 2026-12-10 against the live session (46 agents, 6 starts in a pty): first
  screen after 0.16-0.21 s, first data after 0.53-0.66 s; 1.2 % of one core while
  running. In a herdr pane: idle agents fold, and `enter` on another workspace's agent
  made herdr focus that pane. Under `textual serve` (from `textual-dev`, not a
  dependency) the app started, updated and took keys in a browser.

## Packaging and herdr plugin

- `uv` project, Python ≥ 3.12, `src/` layout, dependencies: `textual` (no YAML
  library: `workspace.yaml` is flat, see the Copilot section).
  Use the standard library `tomllib` for config.
- Entry point `drover`: no arguments starts the TUI (`--popup`: for a herdr popup, see
  below); `drover snapshot [--json]` prints the snapshot once and exits; `drover
  statusline <claude|copilot> [-- CMD...]` is the statusline writer below; `drover
  herdr-key [KEY] [--remove]` binds a herdr key to the popup, see below.
- Install: `uv tool install git+https://github.com/ppruchnerovic/drover`; from a
  checkout `uv tool install -e .`. Not on PyPI (the PyPI name `drover` belongs to an
  unrelated project). MIT licence (`LICENSE`, `license = "MIT"` in `pyproject.toml`,
  hatchling ≥ 1.27 for PEP 639); changes in `CHANGELOG.md` (Keep a Changelog). The
  version lives in `pyproject.toml` and `herdr-plugin.toml` and is bumped in both
  (README "Releasing").
- `herdr-plugin.toml` (built, step 9): one
  `[[panes]]` entry `drover` (`placement = "split"`, runs the `drover` on PATH through
  `sh -c`, and on a non-zero exit prints the code and waits for Enter so the error can
  be read) and one `[[actions]]` "drover: open" (`herdr/open.sh`: `herdr plugin pane
  open --entrypoint drover --focus`, beside `$HERDR_PANE_ID`). drover reads the whole
  session, so the pane needs no `--cwd`. `min_herdr_version = "0.9.5"`,
  the version checked. Install it with `herdr plugin install ppruchnerovic/drover`
  (herdr 0.9.5 installs plugins from GitHub), or from a checkout with `herdr plugin link
  <checkout>`. Checked 2026-12-10 in
  a throwaway session: the action opened a split running drover against that session
  (the pane gets that session's `HERDR_SOCKET_PATH`), and after a SIGKILL of drover the
  pane stayed open with "drover exited 137. Press Enter to close."
- Popup (built, drover-au6): a second `[[panes]]` entry `popup` (`placement = "popup"`,
  `width` and `height` `"90%"`, runs `drover --popup` with the same wait-for-Enter
  wrapper) and a second action "drover: open in popup" (`herdr/popup.sh`: `herdr plugin
  pane open --entrypoint popup`). What herdr 0.9.5 does, checked 2026-12-18 in a
  throwaway session: `herdr plugin pane open --help` lists only overlay, split, tab and
  zoomed, but `popup` works, in the manifest and as `--placement popup`. A popup is not
  a pane: its process gets `HERDR_SOCKET_PATH` (and `HERDR_SESSION`, the plugin
  variables and the focused pane in `HERDR_PLUGIN_CONTEXT_JSON`) but no `HERDR_PANE_ID`,
  it takes every key until its command exits, and there is one per session (a second
  open answers `ui_busy`, the API method `popup.close` closes it). `herdr agent focus`
  under an open popup moves the focus and leaves the popup open, and the new focus
  holds when the popup closes. Hence `--popup`: after a successful focus drover exits,
  so that the popup closes and the agent's pane is in front; a failed focus keeps it
  open with the error; `esc` exits once no filter is shown (a shown filter is cleared
  first, as without `--popup`). The popup's key cannot close it again: the popup gets
  the key.
- The key (built, drover-au6): a plugin manifest cannot declare keys; a binding is a
  `[[keys.command]]` table with `type = "plugin_action"` and `command = "drover.popup"`
  in the user's herdr config (`$HERDR_CONFIG_PATH`, else
  `$XDG_CONFIG_HOME/herdr/config.toml`). `drover herdr-key [KEY]` (`herdr_key.py`)
  writes it between the marker lines `# >>> drover >>>` and `# <<< drover <<<`: appended
  to the file, or replaced where it stands when the key changes; `--remove` takes the
  block out and leaves the file as it was. Default key `prefix+a`, free in herdr 0.9.5's
  defaults. It is the one place where drover writes outside its cache, so it is careful:
  it writes nothing when the block is already there, when the config is not valid TOML,
  when the result would not hold the binding (`keys.command` is not an array of tables)
  or when the config already binds the key (a `[[keys.command]]` entry or a `[keys]`
  action; herdr's built-in defaults are not known to drover); it keeps the old file as
  `config.toml.bak-<date>-<time>`,
  writes through a temporary file, keeps the file mode and follows a symlinked config.
  Then it runs `herdr server reload-config`, and says so when no herdr runs or when
  herdr does not have the plugin's popup action. Not done on `herdr plugin install` by a
  `[[build]]` command: that would change the user's keys without being asked, `herdr
  plugin link` skips build commands, and `drover` need not be installed at that time.
  Checked 2026-12-18 with `tools/check_herdr_popup.py` (throwaway session with its own
  `HERDR_CONFIG_PATH`, a herdr client attached in a pseudo-terminal, one blocked and two
  idle agents): `prefix+a` started `drover --popup` 40-100 ms after the key, enter
  focused the blocked agent's pane (an idle one was focused before) and closed the
  popup, and esc closed a second popup without moving the focus. A config with
  onboarding on does not take the key: herdr's onboarding screen gets it.
- Known gap: every opening of the popup is a new process, so the times in status start
  again at `≥0s` and the details take the first-read time to appear (drover-a4a: keep
  the first-seen times in the cache).
- User documentation: `README.md` (install, plugin, the popup key, keys, Claude and
  Copilot opt-in, config, data sources, limits).
- Config: `~/.config/drover/config.toml` (`config.py`): `[subagents] stale_minutes`,
  `[refresh] poll_seconds` (at least 0.5) and `idle_seconds`, `[context]
  yellow_percent` and `red_percent`, and `[windows]` (extra model windows). The
  statusline cache prune age (7 days) is deliberately not a setting.

## Layout

```
drover/
  pyproject.toml
  herdr-plugin.toml
  herdr/open.sh           # the "drover: open" action (split)
  herdr/popup.sh          # the "drover: open in popup" action
  README.md, CHANGELOG.md, LICENSE
  docs/screenshot.svg     # the README screenshot, from tools/render_screenshot.py
  src/drover/
    __main__.py, cli.py
    model.py
    config.py             # ~/.config/drover/config.toml
    herdr.py              # snapshot, focus and the event subscription (EventStream)
    herdr_key.py          # `drover herdr-key`: the popup key in herdr's config.toml
    collector.py
    fmt.py                # short text forms (tokens, durations, models), CLI and UI
    jsonl.py              # incremental tail reader
    windows.toml          # default model → context window
    windows.py            # window lookup (exact key or longest prefix)
    statusline.py         # `drover statusline`: writes the statusline cache (stdlib only)
    statusline_cache.py   # reads the statusline cache (exact context, both kinds),
                          # and prunes old cache files at startup
    adapters/base.py, claude.py, copilot.py
    ui/app.py             # the app: timers, keys, summary and error lines
    ui/table.py           # agent table: cells, context bar, idle fold, filter, layouts
    ui/detail.py          # detail panel for the selected agent
    ui/app.tcss
  tests/
    fixtures/claude/…, fixtures/claude-workflow-end/…, fixtures/copilot/…,
    fixtures/herdr/snapshot.json
    conftest.py, test_claude.py, test_copilot.py, test_collector.py, test_cli.py,
    test_ui.py            # Textual pilot tests over the fixtures
    test_events.py        # EventStream and the UI against a fake herdr socket
    test_statusline.py    # `drover statusline` over the payload fixtures
    test_statusline_cache.py  # pruning the statusline caches
    test_herdr_key.py     # `drover herdr-key`: the block, what it refuses, the manifest
    test_ci_changes.py    # which pull requests skip the test jobs in CI
  tools/
    check.sh              # the gates locally: ruff, pytest on Python 3.12 and 3.13
    pre-push              # opt-in git hook that runs check.sh
    ci_changes.py         # CI: do the changed paths need the test jobs?
    check_herdr_events.py # status-change latency and herdr restart, throwaway session
    check_herdr_focus.py  # enter focuses the right pane, idle folded, throwaway session
    check_herdr_popup.py  # the popup key in a real client: opens, enter focuses and
                          # closes, esc closes; throwaway session and config
    check_claude_context.py, check_copilot_context.py  # estimate vs statusline cache
    context_check.py      # their shared code
    render_screenshot.py  # docs/screenshot.svg from the fixtures, names made up
```

## Steps

1. **Scaffold**: pyproject, entry point, `drover snapshot --json` printing the herdr
   agents only. Ruff, pytest, a Makefile or `uv run` tasks.
2. **Fixtures** (done; see `tests/fixtures/README.md`, built with
   `tools/scrub_fixtures.py` and `tools/fixture_variants.py`): copy small, scrubbed
   slices of real transcripts into `tests/fixtures`:
   a Claude session with running and finished subagents, and a Copilot session with
   `subagent.started` / `completed` and usage records. Remove prompts and outputs;
   keep only structure and numbers. The open format questions are settled above.
3. **Claude adapter** plus tests (context, model, subagents, activity).
4. **Copilot adapter** plus tests (done; `tools/check_copilot_context.py` compares it
   with the live statuslines).
5. **Collector** (done): merge, incremental refresh, status-since tracking;
   `drover snapshot` prints a table (status, agent, project/branch, model, context,
   subagents running/total, time since the session file was written, activity) and
   `--json` the full rows plus `herdr_version`, `protocol` and `generated_at`.
6. **Textual UI** (done): table, idle folding, detail panel, keys, focus jump. Tests
   drive the app with Textual's `pilot` over the fixture data and compare text, not
   SVG snapshots.
7. **herdr events** (done): `events.subscribe` on top of the poll; reconnects after a
   herdr restart; an untested protocol gives a warning, not an error.
8. **Exact Claude context** (P1, right after step 3): read the statusline cache file
   (written by `drover statusline` since step 13). Opt-in: only a statusline that runs
   the writer creates the file. The README (step 9) documents it.
9. **herdr plugin manifest** and README (done): install, keys, config, data sources;
   the "Done when" check below.
10. **Exact Copilot context** (done, drover-yjc.12): the same opt-in cache in
    `~/.cache/drover/copilot/`, read with the Claude cache code.
11. **Claude workflow runs** (done, drover-yjc.10): workflow agents from the run journal
    and run file, grouped under their run in the detail panel; fixture
    `claude/…c1f0` plus `claude-workflow-end/`.
12. **Prune the statusline caches** (done, drover-yjc.11): drover deletes cache files
    older than 7 days at startup (see "Cache pruning" in the Claude section).
13. **Statusline writer** (done, drover-col.1): `drover statusline`, see "Statusline
    writer"; fixtures `statusline/claude.json` and `statusline/copilot.json`.
14. **Popup on a key** (done, drover-au6): `drover --popup`, the plugin's popup pane and
    action, and `drover herdr-key`, see "Packaging and herdr plugin".

## Done when

- `drover` starts in under 1 s with the current ~45 agents, and a status change shows
  up within 2 s (events) or 5 s (poll).
- Context % for a live Claude agent is within 2 points of what its statusline shows;
  exact once step 8 is in.
- Running and finished subagent counts match the transcripts for one Claude and one
  Copilot session that use subagents.
- Enter focuses the right herdr pane; idle agents are hidden by default.
- The tool uses little CPU when idle, because only changed files are re-read.
- `uv run pytest` passes; no real prompt or output text in the fixtures.

Checked 2026-12-10 (step 9), all pass, live session with 47 agents (3 not idle):

- Start, in a pty, 5 runs: first screen 0.26-0.30 s, first data 0.80-0.92 s (slower
  than step 6's 0.53-0.66 s: `drover snapshot` now takes 0.48-0.63 s wall, with more
  agents and session files). Status change (`tools/check_herdr_events.py`): events
  35-108 ms (median 73 ms, 10 changes); poll only 3.7-4.4 s (5 changes).
- Context: `tools/check_claude_context.py` 23 of 23 Claude agents exact, largest
  difference 0.5 points; `tools/check_copilot_context.py` 24 of 24 Copilot agents, 1.3.
- Subagents: running/total/done/failed counted straight from the files (meta
  `finished`, task notifications, file age; Copilot `subagent.started` /
  `completed` / `failed` by `toolCallId`) equal drover's for all 15 live sessions with
  subagents (6 Claude, 9 Copilot, 0 running), and for a Claude session while a subagent
  ran (1/1 running, then 0/1, 1 done). No live Copilot subagent was running; running
  Copilot subagents are covered by the fixture tests.
- `tools/check_herdr_focus.py` (throwaway session, 3 non-idle and 2 idle agents): idle
  folded at start; enter on each non-idle agent, starting from an idle pane, focused it
  after 62-63 ms.
- CPU: 1.1 % of one core over 60 s with the live session.
- 195 tests pass; `test_fixtures.py` finds no home path or user name, and the only
  fixture strings of six or more words are the task-notification markup (IDs and status).

## Risks

- **Internal formats change.** Claude and Copilot session files are undocumented. Keep
  the parsing in the adapters, skip unknown events, and show "?" rather than crash.
- **Context numbers** are estimates unless the user opts in to the statusline cache
  (steps 8, 10 and 13), which needs `drover statusline` as the statusline command and a
  refresh within the last 60 s. Mark estimates as such. Without it, drover estimates.
- **Large transcripts**: tail-only first read and byte offsets keep this cheap; test
  with the largest local transcript.
- **herdr API changes** (protocol 22 today): pin `min_herdr_version` in the plugin
  manifest; an unknown `protocol` gives a warning in the UI and in `drover snapshot`.

## Later phases

- **Phase 2**: Codex (`~/.codex/sessions/**/rollout-*.jsonl`: `total_token_usage`,
  `model_context_window`), OpenCode (`~/.local/share/opencode/opencode.db`: `message`
  tokens and cost, child sessions via `parentID`), agy (`~/.gemini/antigravity-cli/brain/`,
  format to be investigated), agents outside herdr.
- **Phase 3**: cost (Copilot `totalNanoAiu`, token pricing for the others), per-agent
  history and timeline, `textual serve` web view, notifications when an agent becomes
  blocked.
