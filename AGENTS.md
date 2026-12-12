# AGENTS.md

Read [`PLAN.md`](PLAN.md) (the spec; fix it in the same change when it is wrong) and
[`CONTRIBUTING.md`](CONTRIBUTING.md) (setup, gates, rules for the code, fixtures,
commits). Only the agent-specific rules are here.

## Git

- One branch per change off `main`: `<type>/<bead-id>-<short-desc>`. When the work is
  done: `git switch main && git merge --ff-only <branch>`, then delete the branch.
- Push, open pull requests or add remotes only when Peter asks.
- Before you push, run `tools/check.sh` (the gates on Python 3.12 and 3.13). On a pull
  request, wait for the one check `tests ok`, not for the single test jobs.
- Never push `refs/dolt/*`. beads' Dolt sync would publish the whole beads database,
  memories included.

## Beads

Only if `bd` is installed. Without it, skip this section: the hooks in `.codex/` then do
nothing.

- `bd` is the only task tracker: no TodoWrite, TaskCreate or Markdown TODO lists.
  Use `bd remember` for persistent knowledge, not MEMORY.md files.
- One bead per session: `bd ready`, `bd update <id> --claim`, meet its acceptance
  criteria, `bd close <id> --reason "<evidence>"`. Commit `.beads/issues.jsonl` with
  the work.
- Never run `bd setup` or `bd init`: they rewrite this file and the hooks.
- Hand off with the changes, the validation, the issue status and any blocked step
  (with the exact command and error).
