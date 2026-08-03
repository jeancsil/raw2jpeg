#!/usr/bin/env bash
set -euo pipefail

APP_NAME="raw2jpeg.app"
TAP="jeancsil/tap/raw2jpeg"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "raw2jpeg is macOS-only." >&2
  exit 1
fi

if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew is required. Install it from https://brew.sh, then re-run this script." >&2
  exit 1
fi

if brew list --formula raw2jpeg >/dev/null 2>&1; then
  if brew outdated --formula raw2jpeg --quiet | grep -qx raw2jpeg; then
    echo "Upgrading raw2jpeg..."
    brew upgrade "$TAP"
  else
    echo "raw2jpeg is already up to date."
  fi
else
  echo "Installing raw2jpeg..."
  brew install "$TAP"
fi

PREFIX_APP="$(brew --prefix)/opt/raw2jpeg/$APP_NAME"
DEST="/Applications/$APP_NAME"

rm -rf "$DEST"
cp -R "$PREFIX_APP" "$DEST"

echo "Installed: $DEST"
open "$DEST"
