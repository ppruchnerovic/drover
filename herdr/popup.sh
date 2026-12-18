#!/bin/sh
# herdr's popup action: drover in a popup over the session (the `popup` pane of
# herdr-plugin.toml, which sets its size). A popup has the keys as soon as it opens.
set -eu

exec "$HERDR_BIN_PATH" plugin pane open --plugin "$HERDR_PLUGIN_ID" --entrypoint popup
