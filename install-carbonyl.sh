#!/usr/bin/env sh
set -eu
if ! command -v npm >/dev/null 2>&1; then
  echo "npm was not found. Install Node.js and npm with your distribution package manager first." >&2
  exit 1
fi
npm install --global carbonyl
if command -v carbonyl >/dev/null 2>&1; then
  echo "Carbonyl installed: $(command -v carbonyl)"
else
  echo "Carbonyl install completed, but its executable is not in PATH." >&2
  exit 1
fi
