# Beads

This directory belongs to [beads](https://github.com/gastownhall/beads) (`bd`), the
issue tracker the maintainer uses for their own work on drover. You do not need it to
contribute: use GitHub Issues and pull requests, as described in
[`CONTRIBUTING.md`](../CONTRIBUTING.md).

- `issues.jsonl` is a read-only export of the issues, kept in git so their state is
  visible without `bd`. The issues themselves live in a local Dolt database
  (`embeddeddolt/`, not in git).
- `config.yaml` and `metadata.json` configure `bd` for this repository.

The Dolt database is never pushed: beads' Dolt sync would store all of it under
`refs/dolt/` on the git remote and publish it, the maintainer's memories included. Do
not push `refs/dolt/*`.

With `bd` installed:

```bash
bd ready                # find available work
bd show <issue-id>      # view issue details
bd update <id> --claim  # claim work
bd close <id>           # complete work
```

[`AGENTS.md`](../AGENTS.md) has the rest of the workflow.
