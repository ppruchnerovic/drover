# For AI agents working on this repository

drover is a Textual TUI that shows the coding agents running in
[herdr](https://herdr.dev): status, context usage, subagents and activity.
[`PLAN.md`](PLAN.md) is the spec: the data model, the data sources, the UI and the
phases. Read it before you start a task, and update it in the same change when a
finding makes it wrong. [`CONTRIBUTING.md`](CONTRIBUTING.md) has the rules for the
code, the fixtures and the commits; this file adds what an agent needs on top.

## Build and test

Python 3.12 or later, managed with [uv](https://docs.astral.sh/uv/) (`src/` layout,
entry point `drover`).

```bash
uv sync                          # create .venv with the dev dependencies
uv run pytest -q                 # tests
uv run ruff check                # lint
uv run ruff format               # format (Python only; Markdown is excluded)
uv run drover                    # the TUI (needs a running herdr)
uv run drover snapshot           # the live herdr agents as a table
uv run drover snapshot --json    # the same, as JSON
```

Run all three gates (`pytest`, `ruff check`, `ruff format --check`) before every
commit.

## Rules for the code

- **drover is read-only towards agents.** The only herdr action it may take is
  `herdr agent focus`. Never run bare `herdr`: it attaches the herdr TUI. In scripts
  use `herdr --session <name> server` or the `herdr api` and `herdr agent`
  subcommands, and run live checks only in a throwaway session
  (`--session drover-test`).
- **Adapters never crash the app.** The Claude Code and Copilot CLI session formats
  are undocumented: an adapter skips what it does not understand.
- **Test fixtures** come from real session files, scrubbed with
  `tools/scrub_fixtures.py`, and must contain no prompts, outputs, file paths or
  names, only structure and numbers.

## Git

The repository has a public remote. Everything that is pushed is published.

- **One branch per change**, based on `main`; never commit on `main` itself. The
  branch name is `<type>/<short-desc>`, with the bead id in front of the description
  when there is one: `git switch main && git switch -c <type>/<bead-id>-<short-desc>`
  (e.g. `feat/drover-yjc.3-claude-adapter`).
- **[Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/)**:
  `<type>(<scope>): <summary>`, imperative, no trailing period.
- Committing on the branch and fast-forward merging it into the local `main` when the
  work is done (`git switch main && git merge --ff-only <branch>`, then delete the
  branch) are allowed.
- **Push and open pull requests only when Peter, the maintainer, asks for it.** If you
  work for a contributor, the same goes for whoever you work for. Do not add remotes
  unless asked.
- **Never push `refs/dolt/*`**, and never run beads' Dolt sync against the git
  remote. That sync stores the whole beads database under `refs/dolt/` on the remote
  and would publish all of it, the memories included. Push branches and tags by name.

## Beads

The maintainer tracks their work with [beads](https://github.com/gastownhall/beads)
(`bd`, in `.beads/`). If `bd` is not installed, skip this section: contributors use
GitHub Issues and pull requests (see [`CONTRIBUTING.md`](CONTRIBUTING.md)), and the
agent hooks in `.claude/settings.json` and `.codex/hooks.json` do nothing without
`bd`.

With `bd`, the hooks load its context at session start (`bd prime`). Run `bd prime`
yourself when that context is missing, for example after a compaction. In Codex
(0.129.0 or later) `/hooks` shows or toggles the hooks, and the beads skill is in
[`.agents/skills/beads/SKILL.md`](.agents/skills/beads/SKILL.md).

```bash
bd ready                # find available work
bd show <id>            # view issue details
bd update <id> --claim  # claim work
bd close <id>           # complete work
bd prime                # refresh the beads context
```

- Use `bd` for **all** task tracking: no TodoWrite, TaskCreate or Markdown TODO
  lists.
- Use `bd remember` for persistent knowledge, not MEMORY.md files.
- **One bead per session**: `bd ready`, claim it, meet its acceptance criteria, and
  close it with a reason that gives the evidence (test output, measurements).
- Issues live in a local Dolt database; `.beads/issues.jsonl` is an export of it
  (auto-export is on), not the source of truth, so do not `bd import` it during normal
  work. Commit that file together with the bead's work, so the issue state is in git.
  Never push the Dolt database itself (see Git).
- Do not run `bd setup claude`, `bd setup codex` or `bd init` here. The hooks and the
  skill are installed already, and these commands write bd's stock instructions back
  into this file and `CLAUDE.md`, including the Dolt sync that must not be used here.

### Ending a session

1. Create beads for any work that is left over.
2. If code changed, run the three gates.
3. Close the finished bead; update the ones still in progress.
4. Commit on the branch and merge as described under Git. No push unless asked.
5. Hand off: the changes, the validation, the issue status, the suggested next
   commands, and any step that was blocked, with the exact command and error.

Explicit instructions from the user win over this list and over the rest of this file.

## Non-interactive shell commands

Shell commands like `cp`, `mv` and `rm` may be aliased to `-i` (interactive) on some
systems, and an agent then hangs waiting for a y/n answer. Use the non-interactive
forms:

```bash
cp -f source dest           # NOT: cp source dest
mv -f source dest           # NOT: mv source dest
rm -f file                  # NOT: rm file
rm -rf directory            # NOT: rm -r directory
cp -rf source dest          # NOT: cp -r source dest
```

Other commands that may prompt: `scp` and `ssh` (use `-o BatchMode=yes`), `apt-get`
(use `-y`), `brew` (set `HOMEBREW_NO_AUTO_UPDATE=1`).
