# Project Instructions for AI Agents

This file provides instructions and context for AI coding agents working on this project.

<!-- BEGIN BEADS INTEGRATION v:1 profile:minimal hash:1105d646 -->
## Beads Issue Tracker

This project uses **bd (beads)** for issue tracking. Run `bd prime` to see full workflow context and commands.

### Quick Reference

```bash
bd ready              # Find available work
bd show <id>          # View issue details
bd update <id> --claim  # Claim work
bd close <id>         # Complete work
```

### Rules

- Use `bd` for ALL task tracking — do NOT use TodoWrite, TaskCreate, or markdown TODO lists
- Run `bd prime` for detailed command reference and session close protocol
- Use `bd remember` for persistent knowledge — do NOT use MEMORY.md files

**Architecture in one line:** issues live in a local Dolt DB; sync uses `refs/dolt/data` on your git remote; `.beads/issues.jsonl` is a passive export. See https://github.com/gastownhall/beads/blob/main/docs/core-concepts/sync-concepts.md for details and anti-patterns.

## Agent Context Profiles

The managed Beads block is task-tracking guidance, not permission to override repository, user, or orchestrator instructions.

- **Conservative (default)**: Use `bd` for task tracking. Do not run git commits, git pushes, or Dolt remote sync unless explicitly asked. At handoff, report changed files, validation, and suggested next commands.
- **Minimal**: Keep tool instruction files as pointers to `bd prime`; use the same conservative git policy unless active instructions say otherwise.
- **Team-maintainer**: Only when the repository explicitly opts in, agents may close beads, run quality gates, commit, and push as part of session close. A current "do not commit" or "do not push" instruction still wins.

## Session Completion

This protocol applies when ending a Beads implementation workflow. It is subordinate to explicit user, repository, and orchestrator instructions.

1. **File issues for remaining work** - Create beads for anything that needs follow-up
2. **Run quality gates** (if code changed) - Tests, linters, builds
3. **Update issue status** - Close finished work, update in-progress items
4. **Handle git/sync by active profile**:
   ```bash
   # Conservative/minimal/default: report status and proposed commands; wait for approval.
   git status

   # Team-maintainer opt-in only, unless current instructions forbid it:
   git pull --rebase
   git push
   git status
   ```
5. **Hand off** - Summarize changes, validation, issue status, and any blocked sync/commit/push step

**Critical rules:**
- Explicit user or orchestrator instructions override this Beads block.
- Do not commit or push without clear authority from the active profile or the current user request.
- If a required sync or push is blocked, stop and report the exact command and error.
<!-- END BEADS INTEGRATION -->


## Build & Test

Python >= 3.12, managed with uv (`src/` layout, entry point `drover`).

```bash
uv sync                          # create .venv with dev dependencies
uv run pytest -q                 # tests
uv run ruff check                # lint
uv run ruff format               # format (Python only; markdown is excluded)
uv run drover                    # the TUI (needs a running herdr)
uv run drover snapshot           # live herdr agents as a table
uv run drover snapshot --json    # same, as JSON
```

Run all three of pytest, `ruff check` and `ruff format --check` before committing.

## Architecture Overview

drover is a Textual TUI that shows the coding agents running in herdr: status, context
usage, subagents and activity. `PLAN.md` is the spec: data model, data sources, UI, and
the phases. Read it before starting a bead, and update it in the same change when a
finding changes it.

## Conventions & Patterns

- One bead per session: `bd ready`, claim it, meet its acceptance criteria, close it
  with a reason that gives the evidence (test output, measurements).
- One branch per bead, because edits on `main` are blocked by a hook:
  `git switch main && git switch -c <type>/<bead-id>-<short-desc>` (e.g.
  `feat/drover-yjc.3-claude-adapter`). Commit with a Conventional Commits message.
  When the bead is closed: `git switch main && git merge --ff-only <branch>` and delete
  the branch. Committing and merging locally are allowed; do not push and do not add
  remotes unless the user asks.
- Beads issues are exported to `.beads/issues.jsonl` (auto-export is on). Commit that
  file together with the bead's work, so the issue state is in git until there is a
  remote.
- drover is read-only towards agents: the only herdr action it may take is
  `herdr agent focus`. Never run bare `herdr` (it attaches the TUI).
- Test fixtures come from real session files and must contain no prompts, outputs,
  file paths or names, only structure and numbers.
- Session formats are undocumented: adapters skip what they don't understand and
  never crash the app.
