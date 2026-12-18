# drover

[![Tests](https://github.com/ppruchnerovic/drover/actions/workflows/tests.yml/badge.svg)](https://github.com/ppruchnerovic/drover/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](pyproject.toml)

A drover drives a herd. `drover` is a terminal UI that shows what the coding agents in
your [herdr](https://herdr.dev) session are doing: which ones are blocked or working,
how full their context window is, which subagents they have started and what they did
last. Idle agents fold into one line, so the ones that need you come first.

[herdr](https://github.com/herdrdev/herdr) runs coding agents (Claude Code, Copilot CLI
and others) in terminal panes, grouped in workspaces and tabs, and tracks whether each
one is working, blocked, done or idle. drover reads that from herdr and adds what is in
the agents' own session files.

![drover with a blocked Copilot CLI agent, a working Claude Code agent with five subagents, and three idle agents folded into one line](docs/screenshot.svg)

Phase 1 knows two agents: Claude Code and GitHub Copilot CLI. Other agents that herdr
detects are listed with what herdr knows about them (status, pane, directory, title).
drover only reads: the one thing it asks herdr to do is focus a pane. (`drover
herdr-key`, which you run once if you want a key for it, adds that key to herdr's
config.)

## Install

Needs Python 3.12 or later, [uv](https://docs.astral.sh/uv/) and herdr 0.9.5 or later,
on Linux or macOS.

```bash
uv tool install git+https://github.com/ppruchnerovic/drover   # puts `drover` on your PATH
herdr plugin install ppruchnerovic/drover                     # optional: the herdr plugin
drover herdr-key                                              # optional: prefix+a opens drover in a popup
```

`uv tool upgrade drover` updates the tool, `herdr plugin update` the plugin. If uv
fails with a certificate error behind a TLS-inspecting proxy, add `--native-tls`.

drover is not on PyPI. The `drover` package on PyPI is an unrelated project: do not
`pip install drover`.

### As a herdr plugin

The plugin adds two actions to herdr:

- **drover: open in popup** opens drover in a popup over the session, at 90% of its
  size. A herdr popup takes every key until it closes, so there `enter` focuses the
  agent's pane and closes drover, and `esc` or `q` closes it without going anywhere.
  herdr shows one popup at a time.
- **drover: open** opens drover in a split beside the focused pane, where it keeps
  running.

Both run the `drover` found on your PATH, so install the tool first. If drover cannot
start or crashes, the popup or pane stays open with the error until you press Enter.
`herdr plugin uninstall drover` removes the plugin again.

### A key for the popup

A herdr plugin cannot bring its own keys, so `drover herdr-key` adds one to herdr's
config for you:

```bash
drover herdr-key              # prefix+a (ctrl+b, then a) opens drover in a popup
drover herdr-key ctrl+alt+a   # another key, in herdr's key syntax; changes it later too
drover herdr-key --remove     # takes the key out again
```

It appends this block to `~/.config/herdr/config.toml` (`$HERDR_CONFIG_PATH` respected)
and asks the running herdr to reload its config:

```toml
# >>> drover >>>
[[keys.command]]
key = "prefix+a"
type = "plugin_action"
command = "drover.popup"
description = "drover: agents in a popup"
# <<< drover <<<
```

The rest of the file stays as it is, and the old file is kept beside it as
`config.toml.bak-<date>-<time>`. Nothing is written when the config already binds the
key to something else, when it is not valid TOML, or when the block is already there.
drover only knows the bindings in your config, not herdr's built-in ones: `prefix+a` is
free in herdr 0.9.5, for another key look at herdr's help (`prefix+?`) first. You can
also add the block by hand.

### On its own

Run `drover` in any terminal on the machine where herdr runs. Inside a herdr pane it
uses that pane's herdr session (`$HERDR_SOCKET_PATH`); elsewhere the default session.

```bash
drover                    # the TUI
drover snapshot           # the agents once, as a table
drover snapshot --json    # the same as JSON, for scripts
drover statusline claude  # statusline command that saves the exact context, see below
drover herdr-key          # a herdr key that opens drover in a popup, see above
drover --popup            # the TUI for a herdr popup: enter and esc also close it
```

## Keys

| Key            | Does                                                             |
| -------------- | ---------------------------------------------------------------- |
| `enter`        | focus the agent's herdr pane (on the idle line: show/hide idle); in the popup this also closes drover |
| `i`            | show or hide idle agents                                         |
| `/`            | filter: every word must match the row; `enter` keeps it, `esc` clears it |
| `space`        | show or hide the detail panel                                    |
| `r`            | refresh now, idle agents included                                |
| `j` / `k`      | down / up (arrow keys work too)                                  |
| `q`            | quit                                                             |
| `esc`          | in the popup: quit, once no filter is shown                      |

The columns: status (`●` working, `▲` blocked, `✓` done, `·` idle), agent kind,
project and git branch, model, context use, subagents running/total, time in the
current status, and the last tool call. A `≥` before the time means the status was
already set when drover first saw it. The detail panel shows the selected agent's
subagents (type, description, model, state, tokens) and its last tool calls. A Claude
workflow run gets one line there (its name and how many of its agents are running, done,
failed), with its agents that are not done under it; its agents count in the subagent
totals like any other subagent.

In a pane narrower than about 85 columns the table drops the model column (the detail
panel still shows it) and shortens the context bar; below about 65 it shows the context
% without a bar. The project and activity are cut with `…` to fit.

## Exact context (opt-in)

By default drover estimates the context % (`~` before the % marks an estimate). Claude
Code transcripts record the tokens in use but not the size of the context window, so
drover takes the window from the model; for Copilot CLI it uses the last usage record
in `events.jsonl`, which runs up to about 2 points below what the CLI shows.

Both CLIs pass the exact numbers to their statusline command. `drover statusline` saves
them for drover: make it the statusline command and put your own statusline command, if
you have one, after `--`. Claude Code, in `~/.claude/settings.json`:

```json
"statusLine": {
  "type": "command",
  "command": "drover statusline claude -- ~/.claude/statusline.sh",
  "refreshInterval": 15
}
```

Copilot CLI, in `~/.copilot/settings.json`:

```json
"statusLine": {
  "type": "command",
  "command": "drover statusline copilot -- ~/.copilot/statusline.sh",
  "refreshInterval": 15
}
```

On every refresh it reads the JSON the CLI pipes in, writes
`~/.cache/drover/<kind>/<session_id>.json` (`$XDG_CACHE_HOME` respected), then runs your
command with the same input and passes its output and exit code through, so your
statusline looks as before. It adds about 35 ms per refresh. Without a command it
prints the model and the context %, e.g. `Opus 5.5 · 28%`. Problems with the cache
never break the statusline. If Copilot CLI does not show the statusline, check that
`footer.showCustom` is not off (the version tested, 1.0.124, also had `"experimental":
true`).

drover shows the exact numbers for sessions whose file is under a minute old and falls
back to the estimate otherwise. The CLIs redraw the statusline when something changes;
`"refreshInterval": 15` also redraws it every 15 s while the agent is idle, which keeps
the file fresh. Copilot CLI reads `statusLine` only when a session starts, so sessions
that are already running keep their old command until you restart them; a new session
started with it shows exact numbers in drover from its first message on.

Nothing in the statusline deletes these files (one of about 160 bytes per session).
drover does: each start (the TUI and `drover snapshot`) deletes the `<session_id>.json`
files in those two directories that were last written more than 7 days ago. Anything
else there (other files, temp files, directories, symlinks) is left alone, and a problem
with the directories never stops drover. A file is only used while it is under a minute
old, so nothing is lost; the 7 days are not a setting.

### The cache file, for other statusline writers

Any statusline can feed drover by writing the file itself. Path:
`$XDG_CACHE_HOME/drover/<kind>/<session_id>.json` (default `~/.cache/drover/`), where
`<kind>` is `claude` or `copilot` and `<session_id>` is the payload's `session_id`
(letters, digits, `_` and `-`, starting with a letter or digit). Content, one JSON
object:

```json
{"session_id":"…","model":"claude-opus-5-5","context_window_size":1000000,"used_percentage":4.4,"tokens":44103,"ts":1796938595}
```

| Field                 | Claude Code payload                          | Copilot CLI payload                             |
| --------------------- | -------------------------------------------- | ----------------------------------------------- |
| `model`               | `model.id`                                   | `model.id`                                      |
| `context_window_size` | `context_window.context_window_size`         | `context_window.displayed_context_limit`        |
| `used_percentage`     | `context_window.used_percentage`             | `context_window.current_context_used_percentage` |
| `tokens`              | `input_tokens + cache_creation_input_tokens + cache_read_input_tokens` of `context_window.current_usage` (null before the first response) | `context_window.current_context_tokens` |
| `ts`                  | when the file was written, epoch seconds     | the same                                        |

drover uses a file when `ts` is under 60 s old and `context_window_size` and `tokens`
are integers. Copilot's `context_window.context_window_size` and `used_percentage` are
session totals, not the context window: do not use them. Write a temp file in the same
directory whose name starts with `.` and rename it over the `.json`, so drover never
reads half a file and its pruning leaves the temp file alone.

## Configuration

`~/.config/drover/config.toml` (`$XDG_CONFIG_HOME` respected). Every key is optional; a
missing or broken file gives the defaults.

```toml
[subagents]
stale_minutes = 30     # a subagent with no end marker counts as running for this long
                       # after its last write, then as unknown

[refresh]
poll_seconds = 5       # how often drover asks herdr for the agents (at least 0.5)
idle_seconds = 30      # how often idle agents' session files are re-read

[context]              # the context bar is green below yellow_percent,
yellow_percent = 60    # yellow up to red_percent
red_percent = 85       # and red from there

[windows]              # context-window sizes in tokens, added to or overriding the
"claude-opus-5" = 1_000_000   # built-in table; a key matches a model ID exactly or as
                              # a prefix (the longest key wins)
```

The built-in window table is `src/drover/windows.toml`.

## Where the data comes from

- **herdr**: `herdr api snapshot` every `poll_seconds` for the live agents, their
  status, pane, workspace, tab, directory and session ID, plus a subscription to
  herdr's events so that a status change shows at once (typically under 0.1 s).
  Enter runs `herdr agent focus <pane>`.
- **Claude Code**: `~/.claude/projects/*/<session_id>.jsonl` for model, context, title
  and tool calls, `<session_id>/subagents/agent-*.{jsonl,meta.json}` for subagents,
  `<session_id>/subagents/workflows/wf_*/` and `<session_id>/workflows/wf_*.json` for
  workflow runs, and the opt-in cache above for the exact window.
- **Copilot CLI**: `~/.copilot/session-state/<session_id>/events.jsonl` and
  `workspace.yaml`, and the opt-in cache above for the exact context.

Session files are read incrementally: the first read parses only the last ~2 MB of a
file, later reads only what was appended, and files whose size and modification time
have not changed are not read at all. Idle agents are re-read every `idle_seconds`.

## Limits

- Only agents running in herdr are shown, and only Claude Code and Copilot CLI get
  details (context, model, subagents, activity).
- The session file formats are undocumented and may change; drover skips what it does
  not understand and shows `—` for what it could not find, rather than crash. A herdr
  API protocol other than the tested one (22) gives a warning line, not an error.
- Context numbers are estimates unless the opt-in above is on for that agent kind.
- Time in status is measured from when drover first saw the status (herdr does not give
  timestamps), hence the `≥`. Every opening of the popup starts a new drover, so there
  the times start again at `≥0s`; a drover in a split keeps counting.
- Plain subagents are a flat list: the files do not say which subagent started which.
  Only workflow agents are grouped, under their run.
- A subagent that was killed, or whose session died, has no end marker; it shows as
  running until `stale_minutes` after its last write, then as unknown. A workflow agent
  without an end shows as unknown (failed if the run was killed) as soon as its run
  has ended.
- Below about 60 columns the right edge of the activity column is cut off.
- No cost, no history, no web view yet (see `PLAN.md` for the later phases).

## Development

```bash
git clone https://github.com/ppruchnerovic/drover.git
cd drover
uv sync                   # .venv with the dev dependencies
uv tool install -e .      # `drover` on your PATH, pointing at the checkout
herdr plugin link .       # the plugin from the checkout (unlink: herdr plugin unlink drover)
```

`-e` keeps the install pointing at the checkout, so a `git pull` updates it. If you
installed drover from GitHub before, `uv tool install -e . --force` and `herdr plugin
uninstall drover` first. herdr reads `herdr-plugin.toml` when the plugin is linked: link
it again after changing the manifest. The gates, all three before a commit:

```bash
uv run pytest -q
uv run ruff check && uv run ruff format --check
tools/check.sh            # all of them, pytest on Python 3.12 and 3.13
```

`PLAN.md` is the design document and [`CHANGELOG.md`](CHANGELOG.md) lists the changes.
`tools/` holds live checks: `check_claude_context.py` and `check_copilot_context.py`
compare drover's context estimate with the exact numbers `drover statusline` saves;
`check_herdr_events.py` and `check_herdr_focus.py` start a throwaway herdr session to
time status changes and test enter → focus; `check_herdr_popup.py` attaches a herdr
client to one, presses the popup key and checks that enter leaves the agent's pane
focused and the popup closed. `render_screenshot.py` renders
`docs/screenshot.svg` from the test fixtures.

### Releasing

1. Bump `version` in `pyproject.toml` and `herdr-plugin.toml` together (they must
   match), then `uv lock`.
2. Move the `Unreleased` entries in `CHANGELOG.md` under the new version with the
   date, and add its compare link.
3. Re-render the screenshot if the UI changed: `uv run python tools/render_screenshot.py`.
4. Tag `vX.Y.Z` on `main` and create the GitHub release from the changelog entry.

## Contributing

Issues and pull requests are welcome: [`CONTRIBUTING.md`](CONTRIBUTING.md) has the
setup, the gates and the rules for fixtures and adapters. Report security problems
privately as [`SECURITY.md`](SECURITY.md) describes, not in a public issue. The
[code of conduct](CODE_OF_CONDUCT.md) applies everywhere in the project.

## License

[MIT](LICENSE)
