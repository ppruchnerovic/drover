"""tools/ci_changes.py: which pull requests skip the test jobs in CI."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "tools" / "ci_changes.py"
_spec = importlib.util.spec_from_file_location("ci_changes", SCRIPT)
assert _spec and _spec.loader
ci_changes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_changes)


@pytest.mark.parametrize(
    "paths",
    [
        ["README.md"],
        ["CHANGELOG.md", "PLAN.md", "CONTRIBUTING.md"],
        ["docs/screenshot.svg"],
        [".beads/issues.jsonl", "README.md"],
        ["LICENSE"],
        [".github/PULL_REQUEST_TEMPLATE.md"],
        ["docs/sub/page.md", "\n"],
    ],
)
def test_docs_and_beads_only_skip_the_tests(paths):
    assert ci_changes.needs_tests(paths) is False


@pytest.mark.parametrize(
    "paths",
    [
        [],
        ["README.md", "src/drover/app.py"],
        [".github/workflows/tests.yml"],
        [".github/workflows/README.md"],
        [".github/dependabot.yml"],
        ["tests/fixtures/README.md"],
        ["tools/ci_changes.py"],
        ["src/drover/notes.md"],
        ["pyproject.toml"],
        ["uv.lock", ".beads/issues.jsonl"],
        ["herdr-plugin.toml"],
        ["herdr/open.sh"],
        ["LICENSE.txt"],
        ["docs.py"],
    ],
)
def test_anything_else_runs_the_tests(paths):
    assert ci_changes.needs_tests(paths) is True


@pytest.mark.parametrize(
    ("stdin", "out"),
    [("README.md\n.beads/issues.jsonl\n", "false"), ("README.md\nsrc/drover/app.py\n", "true")],
)
def test_cli_reads_paths_on_stdin(stdin, out):
    run = subprocess.run(
        [sys.executable, "-I", str(SCRIPT)], input=stdin, capture_output=True, text=True
    )
    assert run.returncode == 0
    assert run.stdout == out + "\n"
