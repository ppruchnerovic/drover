#!/bin/sh
# herdr's open action: drover in a split beside the focused pane, focused so that
# its keys work at once.
set -eu

set -- --plugin "$HERDR_PLUGIN_ID" --entrypoint drover --focus
[ -n "${HERDR_PANE_ID:-}" ] && set -- "$@" --target-pane "$HERDR_PANE_ID"

exec "$HERDR_BIN_PATH" plugin pane open "$@"
