"""Decide whether a pull request needs the test jobs, from the paths it changes.

The `changes` job in .github/workflows/tests.yml pipes `git diff --name-only
base...head` into this script and reads `true` (run the tests) or `false` (skip them)
from stdout. A pull request skips the tests only when every path it changes is
documentation or tracker state: a Markdown file, something under docs/ or .beads/, or
LICENSE. Paths under the code, test, tool and CI directories always run them, even
Markdown files there, and so does an empty list.

Try it locally:

    git diff --name-only main...HEAD | python3 -I tools/ci_changes.py
    printf 'README.md\\nsrc/drover/app.py\\n' | python3 -I tools/ci_changes.py
"""

import sys
from collections.abc import Iterable
from fnmatch import fnmatchcase

# Changes here always run the tests, whatever the file type.
CODE = (".github/workflows/", "src/", "tests/", "tools/", "herdr/")
CODE_FILES = frozenset({"pyproject.toml", "uv.lock", "herdr-plugin.toml"})
# Changes that never need the tests, unless they are under one of CODE.
DOCS = ("*.md", "docs/*", ".beads/*", "LICENSE")


def needs_tests(paths: Iterable[str]) -> bool:
    paths = [p.strip() for p in paths if p.strip()]
    if not paths:
        return True
    for path in paths:
        if path in CODE_FILES or path.startswith(CODE):
            return True
        if not any(fnmatchcase(path, pattern) for pattern in DOCS):
            return True
    return False


def main() -> int:
    print("true" if needs_tests(sys.stdin) else "false")
    return 0


if __name__ == "__main__":
    sys.exit(main())
