# One-command install: `install.sh`

**Date:** 2026-08-02
**Status:** Ready for implementation — human partner approved this design and the
push-directly-to-main, no-PR workflow described below.
**Builds on:** `docs/specs/2026-08-02-brew-installability.md`

## Problem

`brew install jeancsil/tap/raw2jpeg` alone does not put `raw2jpeg.app` anywhere
the user can open it — Homebrew formulae cannot write outside their own prefix,
so a second manual step (`cp -R ... /Applications/`) is required today. That
second step is the actual friction the user is asking to remove.

A more serious problem exists right now on `main`: commit `c885435` added a
`post_install` hook to `packaging/raw2jpeg.rb` that tries to symlink the app
into `/Applications` automatically, and rewrote the README to say
"that's it." This was tried against the real, live formula in an earlier
session, and failed:

```
ln: /Applications/raw2jpeg.app: Operation not permitted
```

Modern macOS's App Management TCC permission blocks a non-interactive
subprocess (which is what a Homebrew `post_install` hook is) from writing into
`/Applications`, with no prompt and no way to pre-grant it. That attempt was
reverted on the live `jeancsil/homebrew-tap` formula (verified via
`gh api repos/jeancsil/homebrew-tap/contents/Formula/raw2jpeg.rb` — the live
formula has the original manual-copy `caveats`, not `post_install`), but the
revert was never applied back to `jeancsil/raw2jpeg`'s own `main`. So `main`
currently documents and ships formula code for an install path that is known
not to work.

## Goal / acceptance test

Two things:

1. `main`'s `packaging/raw2jpeg.rb` and `README.md` match what the live tap
   formula actually does (manual copy, no `post_install`) — no more
   documenting a broken path.
2. A new one-liner works end to end on a clean-ish Mac (Homebrew present,
   `raw2jpeg` not currently installed):

   ```bash
   curl -fsSL https://raw.githubusercontent.com/jeancsil/raw2jpeg/main/install.sh | bash
   ```

   and ends with `raw2jpeg.app` open on screen, no other action from the user
   besides possibly approving one macOS permission dialog.

## Design

### 1. Revert the broken `post_install` attempt

In `packaging/raw2jpeg.rb`, remove the `post_install` method added in
`c885435` and restore the original `caveats` block (manual `cp -R`
instructions) — i.e. bring this file back to parity with what's already live
on `jeancsil/homebrew-tap` today. In `README.md`, drop the "that's it"
wording from the same commit.

### 2. `install.sh` at the repo root

Root, not `scripts/`, so the curl URL stays short. Contents:

```bash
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
```

Why this can succeed where `post_install` couldn't: it runs as a normal
interactive process the user launched themselves (a Terminal running `bash`),
not a subprocess spawned by Homebrew's own internals — so if macOS gates the
`/Applications` write behind a TCC prompt at all, there's an actual dialog for
the user to approve, the same as any other Mac app installer. This is the
part that has to be verified against a real machine (see Testing below); it
is not guaranteed by reading Apple's docs alone.

`brew outdated` gates the upgrade call so a real upgrade failure still aborts
the script (via `set -e`) instead of being swallowed the way a bare
`brew upgrade ... || true` would swallow it — only the "nothing to do" case is
skipped, not actual errors.

### 3. README changes

- Install section leads with the `curl | bash` one-liner as the recommended
  path.
- Keep `brew install` + manual `cp -R` documented immediately after, as the
  fallback for people who don't want to pipe a remote script into `bash`.
- "From source" section is unchanged.

### 4. Git workflow

No PR. Branch from `origin/main` (both the primary checkout and this
worktree's branch are currently behind `origin/main`, which already has the
merged GUI PR plus the stray `c885435` commit), commit the revert +
`install.sh` + README changes there, push directly to `origin main`
(fast-forward). This is a strict improvement/bugfix over what's live — safe
to land before the end-to-end script test, since it doesn't change what
`brew install` itself fetches or builds (that's pinned by tag/revision in the
tap formula, untouched by this push).

### 5. Testing, then the release step

Pushing `install.sh` to `main` does not change anything for existing
Homebrew users. The retag is the step that does, so it happens only after a
real test:

1. Human partner runs, on their own Mac:
   ```bash
   brew uninstall raw2jpeg 2>/dev/null
   rm -rf /Applications/raw2jpeg.app
   curl -fsSL https://raw.githubusercontent.com/jeancsil/raw2jpeg/main/install.sh | bash
   ```
   and confirms: no error, any TCC prompt (if one appears) is answerable,
   `raw2jpeg.app` ends up in `/Applications`, and it opens.
2. Only once that's confirmed: bump `pyproject.toml`'s `version` to `1.0.1`
   (it still says `1.0.0` from the first tag — leaving it would make the
   installed package disagree with the formula's own `version` field), commit,
   push to `main`; tag `v1.0.1` at that commit; update
   `jeancsil/homebrew-tap`'s `Formula/raw2jpeg.rb` `url` tag/revision and
   `version` to `v1.0.1`, push. `v1.0.0` is left untouched rather than moved,
   so anything that already resolved it keeps working.
3. Re-verify with a second clean `brew uninstall`/install cycle against the
   now-current formula.

## Explicitly out of scope

- Homebrew Cask conversion — the more idiomatic long-term fix, noted as a
  follow-up, not part of this change.
- Auto-installing Homebrew itself from `install.sh` if it's missing —
  the script points the user at the official installer instead of curling a
  second trust chain on top of the first.
- Code signing / notarization — unchanged from the existing design spec's
  decision to stay unsigned.
- Cleaning up this worktree's unrelated stray `uv.lock` file — a
  pre-existing leftover, not part of this change. (The prior worktree's
  uncommitted edit to `docs/specs/2026-08-02-brew-installability.md` *is*
  brought in, plus a further fix to that spec's Goal section to stop framing
  the manual `cp -R` step as the actual goal — see that file.)

## Report

After the human partner confirms the real-machine test in step 5.1, report
back what was tagged/pushed and ask for the go-ahead to do the tap update in
5.2.
