## What and why

<!-- What the change does and why. Link the issue if there is one ("Fixes #12"). -->

## How I checked it

<!-- The gates, and for UI or herdr changes what you ran by hand. -->

## Checklist

From CONTRIBUTING.md. Tick what applies; delete what does not.

- [ ] `tools/check.sh` passes (ruff, and pytest on Python 3.12 and 3.13), or each of
      `uv run pytest -q`, `uv run ruff check` and `uv run ruff format --check`
- [ ] User-visible change: a line under *Unreleased* in `CHANGELOG.md`
- [ ] `PLAN.md` and the README still true, or fixed here
- [ ] The table or detail panel looks different: `docs/screenshot.svg` re-rendered with `uv run python tools/render_screenshot.py`
- [ ] New or changed fixtures: made with `tools/scrub_fixtures.py`, listed in `tests/fixtures/README.md`, diff read for private strings
