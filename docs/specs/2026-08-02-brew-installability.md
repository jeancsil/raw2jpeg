# Making `brew install jeancsil/tap/raw2jpeg` actually work

**Date:** 2026-08-02
**Status:** Draft — ready for implementation
**Builds on:** `docs/specs/2026-08-02-raw2jpeg-gui-design.md`

## Problem

The GUI feature branch is done and reviewed, but the documented install command does
not work today, for reasons confirmed directly against the real repos:

- `jeancsil/homebrew-tap`'s `Formula/raw2jpeg.rb` has a `url` that points at
  `jeancsil/raw2jpeg`'s public `main` branch. That `main` is at commit `3d5e3d2`
  ("Add MIT license") — an *ancestor* of this feature branch, from before the
  `raw2jpeg` package rewrite. It has no `pyproject.toml`, no `packaging/`, no
  `tools/raw2jpeg-gpu.swift`, no GUI. `brew install` fails partway through the build
  step trying to reach files that don't exist there.
- The formula pins a floating `branch: "main"` rather than a tag/revision, with a
  hardcoded `version "1.0.0"` regardless of what main's tip actually is at install
  time — no reproducibility, and Homebrew's own upgrade/cache logic can't reason
  about it.
- The copy of the formula already pushed to `jeancsil/homebrew-tap` is stale even
  relative to this worktree's `packaging/raw2jpeg.rb` — it predates the fix that
  makes the GPU backend reachable from a Finder-launched `.app` (`$RAW2JPEG_GPU_HELPER`).
  Pushing today's formula content as-is would still ship a bundle that silently
  falls back to the slow `sips` backend.
- No git tag exists yet on `jeancsil/raw2jpeg`.

## Goal / acceptance test

A person who has never touched this repo, on a clean Mac with only Command Line
Tools installed, runs exactly:

```
brew install jeancsil/tap/raw2jpeg
cp -R "$(brew --prefix)/opt/raw2jpeg/raw2jpeg.app" /Applications/
```

and ends up with a working, double-clickable app that converts RAWs using the GPU
backend by default, no manual `PATH`/env setup, no Gatekeeper block. This has to be
verified against the *real* public repos as a stranger would encounter them — not
simulated with a local `file://` URL swap the way earlier packaging verification was
done.

## Steps

### 1. Land this branch on `jeancsil/raw2jpeg`'s real `main`

`git merge-base --is-ancestor` confirms real `main` (`3d5e3d2`) is a clean ancestor
of this branch's tip — landing it is a fast-forward, not a merge with conflicts.
Either a direct `git push origin <this-branch>:main` or a PR merged without a merge
commit both produce the same result; either way this is a push to a real public
repo's default branch and needs explicit sign-off before it's executed, separate
from writing this spec.

### 2. Tag a release

`git tag v1.0.0` at the new `main` tip and push the tag. `pyproject.toml` and the
formula both already say `"1.0.0"` — keeping that number means nothing else needs to
change, but worth confirming that's still the intended version now that this release
includes the GUI, not just the CLI.

### 3. Pin the formula to the tag, not the branch

In `packaging/raw2jpeg.rb`, change:

```ruby
url "https://github.com/jeancsil/raw2jpeg.git", branch: "main"
version "1.0.0"
```

to:

```ruby
url "https://github.com/jeancsil/raw2jpeg.git", tag: "v1.0.0", revision: "<commit sha the tag points at>"
version "1.0.0"
```

Push the updated formula to `jeancsil/homebrew-tap`, replacing the stale copy
already there.

### 4. Verify end-to-end against the real repos

```
brew uninstall raw2jpeg 2>/dev/null
brew untap jeancsil/tap 2>/dev/null
brew install jeancsil/tap/raw2jpeg
```

Confirm, in order: the build succeeds (`swiftc` compiles the GPU helper, PySide6
resources install, the `.app` assembles); `xattr -p com.apple.quarantine
"$(brew --prefix)/opt/raw2jpeg/raw2jpeg.app"` reports nothing (still no Gatekeeper
block — the load-bearing assumption from the GUI design spec); the copied `.app`
opens from Finder; a real conversion run actually uses the GPU backend rather than
silently falling back to `sips` (this is precisely what the `$RAW2JPEG_GPU_HELPER`
fix is supposed to guarantee — this is the first time it will have been checked
against a real Homebrew install rather than a local dev workaround).

### 5. CI on the real repo

`.github/workflows/ci.yml` is already on this branch and becomes part of `main` once
merged — no separate action needed, but worth watching the first real CI run against
`main` post-merge rather than assuming it carries over identically.

## Explicitly out of scope

- Any GUI/UX findings from the final whole-branch review that aren't about
  installability — e.g. Cancel not responding during the scan/metadata-read phase,
  or PySide6 being a hard dependency for what's meant to be a CLI usable with no
  pip installs. Tracked separately; don't block this on them.
- Code signing / notarization — deliberately rejected already (see the GUI design
  spec's Distribution section). Staying unsigned is exactly what keeps the app
  unquarantined; signing would reopen a problem this whole approach avoids.
- Local `make app` / `make gui` dev-loop ergonomics (e.g. `GUI_PYTHON` defaulting to
  whatever `python3` is on `PATH`, which may lack PySide6). Orthogonal to what a real
  Homebrew user experiences, since Homebrew's own virtualenv always has PySide6.

## Open questions

- Fast-forward push directly to `main`, or a PR merged without a merge commit —
  which, and is explicit go-ahead needed before either runs (both touch a real
  public repo's default branch)?
- Keep the version at `1.0.0`, or bump it since this is the first release that
  actually includes the GUI rather than just the CLI?
