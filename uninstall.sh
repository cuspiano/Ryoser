#!/usr/bin/env sh
set -eu
BIN_DIR=${XDG_BIN_HOME:-"$HOME/.local/bin"}
APP_DIR=${XDG_DATA_HOME:-"$HOME/.local/share"}/ryoser
rm -f "$BIN_DIR/ryoser"
rm -rf "$APP_DIR/lib"
printf 'Removed the launcher and package.\nHistory, bookmarks, settings and cache remain in %s (delete it to wipe them).\nDownloads stay where you saved them.\n' "$APP_DIR"
