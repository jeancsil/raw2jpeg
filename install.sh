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

# Piped in via `curl | bash`, this script's own remaining source is read from
# the same pipe as brew's stdin. brew's fresh-install path (tap-trust
# confirmation) reads stdin, which — since it shares that pipe with bash's
# still-unread script text — consumes install.sh's own unexecuted lines,
# silently truncating everything after the call, including the
# /Applications copy. `</dev/null` on just these commands keeps brew off the
# pipe without touching bash's own fd 0, which it needs to keep reading the
# rest of the script from.
if brew list --formula raw2jpeg >/dev/null 2>&1; then
  if brew outdated --formula raw2jpeg --quiet | grep -qx raw2jpeg; then
    echo "Upgrading raw2jpeg..."
    brew upgrade "$TAP" </dev/null
  else
    echo "raw2jpeg is already up to date."
  fi
else
  echo "Installing raw2jpeg..."
  brew install "$TAP" </dev/null
fi

PREFIX_APP="$(brew --prefix)/opt/raw2jpeg/$APP_NAME"
DEST="/Applications/$APP_NAME"

rm -rf "$DEST"
cp -R "$PREFIX_APP" "$DEST"

echo "Installed: $DEST"
open "$DEST"
