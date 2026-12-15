#!/usr/bin/env sh
set -eu
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BIN_DIR=${XDG_BIN_HOME:-"$HOME/.local/bin"}
LIB_DIR=${XDG_DATA_HOME:-"$HOME/.local/share"}/ryoser/lib
command -v python3 >/dev/null 2>&1 || { echo "python3 (3.9+) is required." >&2; exit 1; }
mkdir -p "$BIN_DIR" "$LIB_DIR"
rm -rf "$LIB_DIR/ryoser"
cp -R "$SCRIPT_DIR/ryoser" "$LIB_DIR/ryoser"
find "$LIB_DIR/ryoser" -name __pycache__ -prune -exec rm -rf {} +
install -m 755 "$SCRIPT_DIR/bin/ryoser" "$BIN_DIR/ryoser"
printf '\nRyoser installed.\n  launcher: %s/ryoser\n  package:  %s/ryoser\n' "$BIN_DIR" "$LIB_DIR"
case ":${PATH:-}:" in
  *":$BIN_DIR:"*) printf 'Run it with: ryoser\n' ;;
  *) printf 'Add to your PATH: export PATH="%s:$PATH"\n' "$BIN_DIR" ;;
esac
# leftovers from older releases
for old in "$BIN_DIR/ryoku-browser"; do
  [ -e "$old" ] && printf '\nNote: old launcher %s is still installed (rm it if you no longer need it).\n' "$old"
done
printf '\nNext: ryoser --init-config  (a documented config.lua)\nOptional engines: ./install-carbonyl.sh   |   Browsh: https://github.com/browsh-org/browsh/releases (needs Firefox)\n'
