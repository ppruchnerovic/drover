# Contributing

Thanks for looking. Bug reports, fixes, support for session-format changes in Claude
Code or Copilot CLI, and doc corrections are all welcome. [`PLAN.md`](PLAN.md) is the
design document: the data model, the data sources and the UI. If your change makes it
wrong, fix it in the same pull request.

## Ground rules

- Use [GitHub Issues](https://github.com/ppruchnerovic/drover/issues) for bugs and
  ideas, and pull requests for changes. The issue forms ask for what a report needs:
  **Bug report** for something drover shows wrong or a crash, **Agent support or
  session format change** for a new agent kind or a Claude Code or Copilot CLI version
  that changed its session files. Open an issue before a large change so the
  approach can be agreed first; small fixes can go straight to a pull request. The
  maintainer tracks their own work with [beads](https://github.com/gastownhall/beads)
  (`.beads/`); you do not need it.
- Security problems go through the private route in [`SECURITY.md`](SECURITY.md), not
  a public issue.
- Be kind. The [code of conduct](CODE_OF_CONDUCT.md) applies everywhere in this
  project.

## Local setup

Python 3.12 or later, [uv](https://docs.astral.sh/uv/), and for trying the TUI a
running [herdr](https://herdr.dev) 0.9.5 or later, on Linux or macOS.

```bash
git clone https://github.com/ppruchnerovic/drover.git
cd drover
uv sync                   # .venv with the dev dependencies
uv run drover snapshot    # the live herdr agents as a table
uv run drover             # the TUI
```

The README's [Development](README.md#development) section shows how to put the
checkout on your PATH and link the herdr plugin from it. If uv fails with a certificate
error behind a TLS-inspecting proxy, add `--native-tls`.

## The gates

All three must pass before a commit:

```bash
uv run pytest -q
uv run ruff check
uv run ruff format --check
```

`ruff format` formats the Python code; it leaves Markdown alone.

**Locally**, `tools/check.sh` runs all of them, with pytest on Python 3.12 and 3.13, each
in a throwaway environment built from `uv.lock` (`uv run --isolated --python X`). It
runs every gate even when one fails, prints a summary and exits non-zero if any failed.
Run it before you push; Python 3.12 is tested only here. Behind a TLS-inspecting proxy,
`UV_NATIVE_TLS=1 tools/check.sh`. To run it before every push, link the opt-in hook once
(skip it for one push with `git push --no-verify`):

```bash
ln -s ../../tools/pre-push .git/hooks/pre-push
```

**In CI** (`.github/workflows/tests.yml`, on pull requests and by hand, not on pushes
to `main`), the gates run on Python 3.13 on Linux and macOS. A pull request that
changes only Markdown, `docs/`, `.beads/` or `LICENSE` skips the test jobs
(`tools/ci_changes.py` decides; try it with
`git diff --name-only main...HEAD | python3 -I tools/ci_changes.py`). Wait for the
**`tests ok`** check: it passes when the tests passed or were skipped that way, and
fails otherwise. GitHub's macOS runners are sometimes short of capacity; when a run
fails only because jobs never got a runner (cancelled with no step started),
`.github/workflows/rerun.yml` re-runs its failed jobs once. If it fails, or a run is
still red, re-run the jobs from the Actions tab, or close and reopen the pull request.

## Rules for the code

- **drover only reads.** The one thing it may ask herdr to do is focus a pane
  (`herdr agent focus`, on enter). No other herdr command that changes anything: no
  sending keys, no opening or closing panes, no killing agents. The herdr plugin's
  **drover: open** and **drover: open in popup** actions, which the user starts, are the
  only places that open a pane or a popup. drover never writes to an agent's session
  files either.
- **drover writes only to its cache**, `$XDG_CACHE_HOME/drover/` (default
  `~/.cache/drover/`): the statusline files and their pruning. The one exception is
  `drover herdr-key`, which the user runs to add or remove drover's key in herdr's
  `config.toml`: it changes nothing outside its marked block, keeps a copy of the old
  file, refuses a config it does not understand, and then asks herdr to reload its
  config. Nothing else in drover may write there, and the TUI never runs it.
- **Adapters never crash the app.** The Claude Code and Copilot CLI session formats are
  undocumented and change between versions. An adapter skips what it does not
  understand and shows `—` for what it could not find; a bad line, a missing file or an
  unknown event type must not raise out of it. Add a test with the odd input when you
  fix such a case.
- **`drover statusline` must stay transparent.** The wrapped command gets the same
  input, and its output and exit code pass through unchanged. A problem with the cache
  never breaks the statusline.
- Nothing from the session files goes into logs or `drover snapshot --json` beyond
  what the TUI itself shows (directory, branch, title, model, numbers, the one-line
  tool call summaries and subagent descriptions); never prompts or tool outputs.

## Test fixtures

The tests run against scrubbed slices of real session files in `tests/fixtures/`.
They keep structure and numbers and nothing else: no prompt, output, file path, title
or name.

- Build them with `tools/scrub_fixtures.py` (run it with `python3 -I`), which replaces
  every string not on its allowlist with `REDACTED` and checks the output for your
  home path and login name. Never hand-copy a real session file into the repo.
- [`tests/fixtures/README.md`](tests/fixtures/README.md) lists every fixture, where it
  came from, the edits made after scrubbing (`tools/fixture_variants.py`) and the
  commands to regenerate them. Update it when you add or change a fixture.
- `tests/test_fixtures.py` checks again that no home path or login name got in.
  Read your fixture diff anyway before you commit it: the scrubber cannot know every
  private string.

When a new agent version changes a format, a scrubbed slice from that version plus a
test is the best bug report or pull request.

## The screenshot

`docs/screenshot.svg` in the README is rendered from the fixtures with made-up project
and branch names, never from a live session:

```bash
uv run python tools/render_screenshot.py
```

Re-render it when your change alters what the table or the detail panel looks like,
and commit the SVG with the change.

## Live checks

`tools/` also holds live checks against a real herdr and real agents
(`check_herdr_events.py`, `check_herdr_focus.py`, `check_herdr_popup.py`,
`check_claude_context.py`, `check_copilot_context.py`; the README's [Development](README.md#development) section
says what each does). Run the herdr ones only in a throwaway herdr session
(`--session drover-test`, the default), never in the session you work in. Running bare
`herdr` attaches its TUI; use `herdr --session <name> server` or the `herdr api` and
`herdr agent` subcommands in scripts.

## Docs and the changelog

- User-visible changes get a line under *Unreleased* in [`CHANGELOG.md`](CHANGELOG.md).
- New keys, columns, config options or limits go into the README too.

## Commits and pull requests

- [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/):
  `<type>(<scope>): <summary>`, imperative, no trailing period, for example
  `fix(copilot): skip usage records without a model`. Types used here: `feat`, `fix`,
  `docs`, `test`, `refactor`, `chore`, `ci`.
- One branch per change, based on `main`. Keep a pull request to one topic.
- Say in the pull request how you checked it: the gates, and for UI or herdr changes
  what you ran by hand. The pull request template has a checklist for the rest
  (changelog, docs, screenshot, fixtures).
