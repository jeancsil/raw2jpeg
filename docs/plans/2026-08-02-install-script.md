# Install Script Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the manual `brew install` + `cp -R` two-step with a single `curl | bash` command, and remove the broken `post_install` auto-symlink code currently on `main`.

**Architecture:** A new `install.sh` at the repo root wraps `brew install`/`brew upgrade` and then does the `/Applications` copy itself, as a normal interactive process rather than Homebrew's sandboxed `post_install` hook — the thing that failed with a TCC "Operation not permitted" error. `packaging/raw2jpeg.rb` is reverted to the version already live on `jeancsil/homebrew-tap` (no `post_install`). No test framework changes — verification is a syntax check plus a real run on a real Mac, done by the human partner.

**Tech Stack:** Bash (`set -euo pipefail`), Homebrew, Ruby (formula file, edited as text — no Ruby execution needed).

**Spec:** `docs/specs/2026-08-02-install-script.md` (builds on `docs/specs/2026-08-02-brew-installability.md`)

## Global Constraints

- `install.sh` must be POSIX-friendly `bash` with `set -euo pipefail` at the top.
- `install.sh` must not auto-install Homebrew itself — point the user at `https://brew.sh` and exit if missing.
- `packaging/raw2jpeg.rb`'s reverted content must byte-for-byte match the `caveats` block already live on `jeancsil/homebrew-tap` (verified via `gh api repos/jeancsil/homebrew-tap/contents/Formula/raw2jpeg.rb`), so this repo's copy stops disagreeing with what's actually shipped.
- No PR — commits land on the `install-script` branch (already created, currently 2 commits ahead of `origin/main` with the spec docs) and get pushed straight to `origin main` only after explicit confirmation in chat, per branch strategy in the spec.
- Retagging `v1.0.1` and updating the tap formula's pin happen only after the human partner confirms a real-machine test of `install.sh` succeeded — never before.

---

## File Structure

**Create:**
| Path | Responsibility |
|---|---|
| `install.sh` | One-command installer: checks Homebrew, installs/upgrades the formula, copies the app into `/Applications`, opens it. |

**Modify:**
| Path | Change |
|---|---|
| `packaging/raw2jpeg.rb` | Remove the `post_install` method added in `c885435`; restore the original manual-copy `caveats` block. |
| `README.md` | Install section leads with `install.sh`; `brew install` + manual `cp -R` becomes the documented fallback; drop the "that's it" wording from `c885435`. |
| `pyproject.toml` | Bump `version` from `1.0.0` to `1.0.1` (Task 6 only, after real-machine verification passes) so it stays in sync with the tap formula's `version`. |

No files need splitting — both modified files are small and single-purpose already.

---

### Task 1: Revert the broken `post_install` in `packaging/raw2jpeg.rb`

**Files:**
- Modify: `packaging/raw2jpeg.rb`

**Interfaces:** None — this is formula text, not code consumed by other tasks.

- [ ] **Step 1: Confirm the live tap's `caveats` text**
  Run: `gh api repos/jeancsil/homebrew-tap/contents/Formula/raw2jpeg.rb --jq '.content' | base64 -d | sed -n '/def caveats/,/^  end/p'`
  Expected output:
  ```ruby
  def caveats
    <<~EOS
      raw2jpeg.app was assembled but not installed, since formulae may not
      write outside their prefix. Copy it into /Applications yourself:

        cp -R "#{opt_prefix}/raw2jpeg.app" /Applications/
    EOS
  end
  ```

- [ ] **Step 2: Edit `packaging/raw2jpeg.rb`**
  Delete the `def post_install ... end` block that precedes `def caveats`, and replace the current `def caveats ... end` block with exactly the text confirmed in Step 1.

- [ ] **Step 3: Diff against the live tap to confirm exact parity**
  Run: `gh api repos/jeancsil/homebrew-tap/contents/Formula/raw2jpeg.rb --jq '.content' | base64 -d > /tmp/live-formula.rb && diff /tmp/live-formula.rb packaging/raw2jpeg.rb`
  Expected: no output (only the `url`/`version`/`revision` header lines are allowed to differ — the tap's is pinned to a specific tag/revision, this repo's isn't; confirm any diff shown is only those lines).

- [ ] **Step 4: Commit**
  Run: `git add packaging/raw2jpeg.rb && git commit -m "Revert broken post_install auto-symlink (fails via App Management TCC)"`

---

### Task 2: Add `install.sh`

**Files:**
- Create: `install.sh`

**Interfaces:**
- Produces: an executable script at the repo root, invoked as `curl -fsSL https://raw.githubusercontent.com/jeancsil/raw2jpeg/main/install.sh | bash`. No other task depends on its internals, only its existence at this path.

- [ ] **Step 1: Create `install.sh`**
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

- [ ] **Step 2: Make it executable**
  Run: `chmod +x install.sh`

- [ ] **Step 3: Syntax-check it**
  Run: `bash -n install.sh`
  Expected: no output, exit code 0. (No `shellcheck` available in this environment — this is the available substitute for "run it and confirm it doesn't immediately fail.")

- [ ] **Step 4: Commit**
  Run: `git add install.sh && git commit -m "Add one-command install script"`

---

### Task 3: Update `README.md`

**Files:**
- Modify: `README.md`

**Interfaces:** None — documentation only. References the `install.sh` path from Task 2 and the reverted `packaging/raw2jpeg.rb` caveats from Task 1.

- [ ] **Step 1: Rewrite the Install section**
  Replace the current Install section:
  ```markdown
  ## Install

  **Via Homebrew (easiest):**

  ```bash
  brew install jeancsil/tap/raw2jpeg
  ```

  That's it — the formula puts `raw2jpeg.app` in your Applications folder for
  you (as a symlink, so `brew upgrade` keeps it pointed at the latest version).
  Open it from Launchpad/Spotlight like any other app, or use the `raw2jpeg`
  CLI it also installs.

  The app is unsigned (not notarized), but Homebrew builds it locally on your
  machine when you install, so macOS won't show a Gatekeeper warning.

  **From source:**

  See [Building from source](#building-from-source) below.
  ```
  with:
  ```markdown
  ## Install

  **One command (easiest):**

  ```bash
  curl -fsSL https://raw.githubusercontent.com/jeancsil/raw2jpeg/main/install.sh | bash
  ```

  Installs via Homebrew, copies `raw2jpeg.app` into your Applications folder,
  and opens it. Re-run any time to upgrade.

  **Via Homebrew, manually:**

  ```bash
  brew install jeancsil/tap/raw2jpeg
  cp -R "$(brew --prefix)/opt/raw2jpeg/raw2jpeg.app" /Applications/
  ```

  The app is unsigned (not notarized), but Homebrew builds it locally on your
  machine when you install, so macOS won't show a Gatekeeper warning.

  **From source:**

  See [Building from source](#building-from-source) below.
  ```

- [ ] **Step 2: Commit**
  Run: `git add README.md && git commit -m "Document install.sh as the recommended install path"`

---

### Task 4: Push to `origin main`

**Files:** None (git operation only).

- [ ] **Step 1: Confirm with the human partner before pushing**
  State exactly what's about to be pushed (commit list from `git log origin/main..install-script --oneline`) and get an explicit go-ahead in chat — this is a push to a public repo's default branch, done outside this plan's automated steps.

- [ ] **Step 2: Push**
  Run: `git push origin install-script:main`

- [ ] **Step 3: Verify**
  Run: `gh api repos/jeancsil/raw2jpeg/contents/install.sh --jq '.content' | base64 -d | head -5`
  Expected: the `install.sh` shebang and `set -euo pipefail` line, confirming it's live on `main`.

---

### Task 5: Real-machine verification (human partner)

**Files:** None.

- [ ] **Step 1: Clean slate**
  Human partner runs:
  ```bash
  brew uninstall raw2jpeg 2>/dev/null
  rm -rf /Applications/raw2jpeg.app
  ```

- [ ] **Step 2: Run the real one-liner**
  Human partner runs:
  ```bash
  curl -fsSL https://raw.githubusercontent.com/jeancsil/raw2jpeg/main/install.sh | bash
  ```
  Watches for: any TCC permission dialog (and whether accepting it lets the copy proceed), successful completion, `raw2jpeg.app` present in `/Applications`, app opens.

- [ ] **Step 3: Report result back in chat**
  Pass/fail, and the exact text of any error or permission prompt seen.

---

### Task 6: Retag and update the tap (only after Task 5 passes)

**Files:** None in this repo — operates on `jeancsil/raw2jpeg` (tag) and `jeancsil/homebrew-tap` (formula).

- [ ] **Step 1: Confirm with the human partner before tagging/pushing**
  This touches two public repos' distribution pins — get explicit go-ahead in chat, separate from Task 4's.

- [ ] **Step 2: Bump `pyproject.toml`'s version and push**
  Edit `pyproject.toml`: change `version = "1.0.0"` to `version = "1.0.1"`.
  Run:
  ```bash
  git add pyproject.toml && git commit -m "Bump version to 1.0.1"
  git push origin main
  ```
  This keeps the installed package's own version in sync with the formula's
  `version` field, which the next step also bumps to `1.0.1`.

- [ ] **Step 3: Tag `v1.0.1`**
  Run:
  ```bash
  git tag v1.0.1 $(git rev-parse origin/main)
  git push origin v1.0.1
  ```

- [ ] **Step 4: Update the tap formula**
  Clone `jeancsil/homebrew-tap`, edit `Formula/raw2jpeg.rb`'s `url`/`version` header to `tag: "v1.0.1", revision: "<the pushed commit sha>"` and `version "1.0.1"`, commit, push to its `main`.

- [ ] **Step 5: Re-verify**
  Repeat Task 5's steps once more against the now-current tap formula; confirm still clean.

- [ ] **Step 6: Write the report**
  Short summary (what was tagged/pushed, verification results) — matches the "Report" section of `docs/specs/2026-08-02-install-script.md`.

---

## Self-Review

**Spec coverage:** Problem (broken `post_install`) → Task 1. Goal item 1 (parity with live tap) → Task 1, Step 3. `install.sh` design → Task 2. README changes → Task 3. Git workflow (branch off `origin/main`, no PR, push directly) → Task 4 (branch already created during spec-writing). Testing-then-release ordering → Tasks 5 and 6, explicitly gated in that order. Report → Task 6, Step 5.

**Placeholder scan:** No TBD/TODO; the only bracketed value is `<the pushed commit sha>` in Task 6 Step 3, which is a real value only knowable at execution time (from Task 4's push), not a deferred design decision.

**Type consistency:** `install.sh`'s `$TAP`/`$APP_NAME` are only used within that one script — no cross-task signature to keep consistent. `packaging/raw2jpeg.rb`'s final `caveats` text (Task 1) is the same text Task 3 embeds into the README's fallback instructions — confirmed identical (`cp -R "$(brew --prefix)/opt/raw2jpeg/raw2jpeg.app" /Applications/` matches `cp -R "#{opt_prefix}/raw2jpeg.app" /Applications/` in intent, different interpolation syntax because one's shell and one's Ruby). `pyproject.toml`'s `version` (bumped in Task 6, Step 2) and the tap formula's `version` (bumped in Task 6, Step 4) are bumped to the same `1.0.1` value in the same task, so they can't drift the way they would have if only the formula were bumped.

**Revision note (post-review):** the original draft had `brew upgrade jeancsil/tap/raw2jpeg || true` in `install.sh`, which would have silently swallowed a genuine upgrade failure (not just the "already up to date" case it was meant to cover) and then copied a stale build while reporting success. Task 2's script now checks `brew outdated` first and only calls `brew upgrade` when there's actually something to upgrade, so `set -e` still catches real failures. The original draft also never updated `pyproject.toml`'s `version` when retagging, which would have left the installed package's own version permanently at `1.0.0` while the formula said `1.0.1`; Task 6 now bumps both together.
