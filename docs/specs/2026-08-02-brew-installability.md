# Making `brew install jeancsil/tap/raw2jpeg` actually work

**Date:** 2026-08-02
**Status:** Ready for implementation — human partner has authorized all steps below (merging PR #1, tagging `jeancsil/raw2jpeg`, pushing to `jeancsil/homebrew-tap`, running a real `brew install` against both public repos)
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

The real goal is ease: someone who has never touched this repo should get from a
clean Mac with only Command Line Tools installed to a working, double-clickable
app with as little manual effort as possible. A `brew install` that still requires
a manual follow-up copy step is not that goal — it's just the first prerequisite
(making `brew install` work *at all*, which it didn't before this spec — see
Problem above).

This spec's own acceptance test is scoped to that prerequisite: `brew install
jeancsil/tap/raw2jpeg` succeeds and produces a real, working, GPU-backed
`raw2jpeg.app` once copied to `/Applications`:

```
brew install jeancsil/tap/raw2jpeg
cp -R "$(brew --prefix)/opt/raw2jpeg/raw2jpeg.app" /Applications/
```

verified against the *real* public repos as a stranger would encounter them —
not simulated with a local `file://` URL swap the way earlier packaging
verification was done — with the GPU backend used by default, no manual
`PATH`/env setup, and no Gatekeeper block.

Removing the manual `cp -R` step and getting to an actual one-command install is
tracked in `docs/specs/2026-08-02-install-script.md`, which builds on this one.

## Steps

### 1. Wait for PR #1 to be merged into `jeancsil/raw2jpeg`'s real `main`

The human partner is merging https://github.com/jeancsil/raw2jpeg/pull/1 via
GitHub's UI. Poll rather than assume timing:

```bash
until [ "$(gh pr view 1 --repo jeancsil/raw2jpeg --json state --jq .state)" = "MERGED" ]; do
  sleep 15
done
MERGE_SHA=$(gh pr view 1 --repo jeancsil/raw2jpeg --json mergeCommit --jq .mergeCommit.oid)
```

`$MERGE_SHA` is the commit every later step tags/pins to.

### 2. Tag a release

```bash
git clone https://github.com/jeancsil/raw2jpeg.git /tmp/raw2jpeg-release
cd /tmp/raw2jpeg-release
git tag v1.0.0 "$MERGE_SHA"
git push origin v1.0.0
```

Version stays `1.0.0` — `pyproject.toml` and the formula already say so, and this is
still the first tagged release regardless of the GUI landing in the same tag.

### 3. Sync and pin the tap's formula

Confirmed by diffing `jeancsil/homebrew-tap`'s current `Formula/raw2jpeg.rb` against
this branch's `packaging/raw2jpeg.rb`: the **only** substantive difference is the
`install` method's launcher-write block (the tap copy predates the
`$RAW2JPEG_GPU_HELPER` fix). Everything else — resources, checksums, `test do`,
`caveats` — is identical. So: start from the post-merge `packaging/raw2jpeg.rb`
verbatim (it is now the correct, current version of everything), and only change the
`url`/`version` header block:

```ruby
url "https://github.com/jeancsil/raw2jpeg.git", branch: "main"
version "1.0.0"
```

to:

```ruby
url "https://github.com/jeancsil/raw2jpeg.git", tag: "v1.0.0", revision: "$MERGE_SHA"
version "1.0.0"
```

(substituting the real SHA, not the literal string) and drop the now-stale
"doesn't yet include this feature branch's commits" comment above the `url` line
(lines 6-8 of the current tap copy) — it's no longer true.

```bash
git clone https://github.com/jeancsil/homebrew-tap.git /tmp/homebrew-tap
cp /tmp/raw2jpeg-release/packaging/raw2jpeg.rb /tmp/homebrew-tap/Formula/raw2jpeg.rb
# then hand-edit the url/version block and delete the stale comment as above
cd /tmp/homebrew-tap
git add Formula/raw2jpeg.rb
git commit -m "Pin to v1.0.0, sync GPU-helper-path fix"
git push origin main
```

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

## Report

Write a short final report (status, commands run, verification results,
concerns) to `/tmp/raw2jpeg-brew-install-report.md` and summarize it back.
