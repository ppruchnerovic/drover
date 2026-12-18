# Changelog

User-visible changes, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- drover in a herdr popup: the plugin action **drover: open in popup** opens it over
  the session, and `drover herdr-key` binds a herdr key to it (default `prefix+a`) by
  adding a marked block to herdr's `config.toml`, with a copy of the old file;
  `drover herdr-key <key>` changes the key and `--remove` takes it out again.
- `drover --popup`, which the popup runs: `enter` focuses the agent's pane and closes
  drover, and `esc` closes it once no filter is shown.

## [0.1.0] - 2026-12-11

The first release: phase 1 of [`PLAN.md`](PLAN.md).

### Added

- A Textual TUI (`drover`) listing the coding agents in the current herdr session:
  status, agent kind, project and git branch, model, context use, subagents
  running/total, time in the current status and the last tool call. Blocked and
  working agents come first; idle agents fold into one line (`i` shows them).
- Enter focuses the agent's herdr pane (`herdr agent focus`), the only thing drover
  asks herdr to do. `/` filters the rows, `space` toggles a detail panel with the
  selected agent's subagents and last tool calls, `r` refreshes now.
- Details for Claude Code (transcripts, subagents, workflow runs grouped under their
  run) and GitHub Copilot CLI (`events.jsonl`, `workspace.yaml`, subagents). Other
  agents herdr detects are listed with what herdr knows about them.
- Status changes show at once through a subscription to herdr's events, with a
  `herdr api snapshot` poll as the fallback.
- Estimated context use from the session files, and exact numbers when the opt-in
  statusline writer below is on.
- `drover statusline <claude|copilot> [-- CMD...]`: a statusline command that saves
  the exact context numbers the CLI passes in to `~/.cache/drover/<kind>/` and then
  runs your own statusline unchanged. drover deletes cache files older than 7 days
  when it starts. The cache format is documented for other statusline writers.
- `drover snapshot [--json]`: the agents once, as a table or as JSON.
- A herdr plugin (`herdr-plugin.toml`) with the action **drover: open**, which opens
  drover in a split beside the focused pane.
- Narrow table layouts for panes below about 85 and 65 columns.
- Configuration in `~/.config/drover/config.toml`: subagent staleness, refresh
  intervals, context colour thresholds and extra model context windows.

[Unreleased]: https://github.com/ppruchnerovic/drover/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/ppruchnerovic/drover/releases/tag/v0.1.0
