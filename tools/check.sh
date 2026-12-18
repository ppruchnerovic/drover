#!/usr/bin/env bash
# The gates from CONTRIBUTING.md, run locally: ruff check, ruff format --check, and
# pytest on Python 3.12 and 3.13, each in a throwaway environment built from uv.lock
# with the dev group. CI runs only Python 3.13 (on Linux and macOS), so 3.12 is tested
# here. Runs every gate even when one fails, prints a summary and exits non-zero if
# any failed.
#
#   tools/check.sh                  # from anywhere in the checkout
#   UV_NATIVE_TLS=1 tools/check.sh  # when uv must download behind a TLS-inspecting proxy
#
# tools/pre-push runs it before every git push once linked (see CONTRIBUTING.md).

set -u
cd "$(dirname "$0")/.." || exit 2

PYTHONS=(3.12 3.13)
summary=()
failed=0

gate() {
    local name=$1
    shift
    printf '\n== %s: %s\n' "$name" "$*"
    if "$@"; then
        summary+=("ok    $name")
    else
        summary+=("FAIL  $name")
        failed=1
    fi
}

gate "ruff check" uv run ruff check
gate "ruff format" uv run ruff format --check
for py in "${PYTHONS[@]}"; do
    gate "pytest, Python $py" uv run --isolated --python "$py" pytest -q
done

printf '\n== Summary\n'
printf '%s\n' "${summary[@]}"
if [ "$failed" -ne 0 ]; then
    echo "Some gates failed."
    exit 1
fi
echo "All gates passed."
