## What and why

<!-- What the change does and why. Link the issue if there is one ("Fixes #12"). -->

## How I checked it

<!-- The gates, and for UI or herdr changes what you ran by hand. -->

## Checklist

From CONTRIBUTING.md. Tick what applies; delete what does not.

- [ ] `uv run pytest -q` passes
- [ ] `uv run ruff check` passes
- [ ] `uv run ruff format --check` passes
- [ ] User-visible change: a line under *Unreleased* in `CHANGELOG.md`
- [ ] `PLAN.md` and the README still true, or fixed here
- [ ] The table or detail panel looks different: `docs/screenshot.svg` re-rendered with `uv run python tools/render_screenshot.py`
- [ ] New or changed fixtures: made with `tools/scrub_fixtures.py`, listed in `tests/fixtures/README.md`, diff read for private strings
