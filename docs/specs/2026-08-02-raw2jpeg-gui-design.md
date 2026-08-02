# raw2jpeg GUI — a double-clickable Mac app, distributed via Homebrew

**Date:** 2026-08-02
**Status:** Approved, ready for implementation
**Builds on:** `docs/specs/2026-08-01-raw2jpeg-design.md`

## Problem

`raw2jpeg` works, but using it means opening a terminal and typing two paths. That is
fine for the author and disqualifying for everyone else. The people who most want JPEGs
out of a camera card are the least likely to use a CLI.

The goal is a small GUI application that can be double-clicked from Applications, and
that other people can install without being walked through it.

## Scope

One window, three inputs, one button:

- **Source** — a single RAW file *or* a folder
- **Output folder**
- **Quality** — slider, default 85
- **Convert** — with live progress and a summary when done

Explicitly **not** in v1: thumbnail grids, before/after quality comparison, EXIF
inspection, presets, drag-and-drop of arbitrary selections from Finder. Each is
defensible and each roughly doubles the work. They can follow once the app has been used
against real memory cards.

The CLI remains the primary interface and its behaviour does not change.

## Distribution: why Homebrew, and why a formula

The app will not be signed or notarized. Notarization requires the Apple Developer
Program at $99/year, which is not worth it for this project.

That constraint drives everything else, because unsigned apps normally hit Gatekeeper.
The way out is that **Gatekeeper keys off the `com.apple.quarantine` attribute, which is
applied at download time — not at launch.** An app assembled on the user's own machine
never carries it, and launches with no warning.

So:

| Channel | Quarantined? | Verdict |
|---|---|---|
| `.app` in GitHub Releases | Yes | "raw2jpeg is damaged and can't be opened." Rejected. |
| Homebrew **cask** | Yes — Homebrew applies it deliberately | Puts the problem straight back. Rejected. |
| Homebrew **formula** | No — builds locally | **Chosen.** |

Two further benefits fall out of the formula path:

- Homebrew requires Command Line Tools, so `swiftc` is guaranteed present. The GPU
  helper compiles at install time and every user gets the fast backend by default,
  instead of it being an optional local build.
- A personal tap (`jeancsil/homebrew-tap`) has none of homebrew-core's notability
  requirements, so it works the day it is pushed.

**This quarantine behaviour is the load-bearing assumption of the whole distribution
plan.** Phase 4 must verify it empirically — build the bundle, check
`xattr -p com.apple.quarantine`, launch it from Finder — before Phase 5 builds on it. If
it does not hold, the distribution story changes and it is much cheaper to learn that in
phase 4 than in phase 6.

## Architecture

### The progress seam

`runner.run()` currently prints to stdout and returns an exit code. The GUI needs
structured progress, and scraping the tool's own log lines would be a permanent tax.

`run()` gains an optional `progress` callback. When it is `None`, behaviour is byte-for-byte
what it is today — the CLI passes nothing and is unaffected.

The callback receives events, not formatted strings:

- `scanning` — discovery finished, N RAW files found
- `metadata` — per-file, as capture dates are read
- `planned` — counts for convert / skip / collision
- `converted` / `failed` — per file, with source and destination names
- `done` — final totals and manifest path

Printing then becomes one implementation of this callback rather than a special case,
which is why this is the only edit to existing tested code and why it should not grow
beyond that.

### The GPU backend blocks, and that is a real problem

`gpu.convert_batch()` calls `subprocess.run(..., capture_output=True)`, which returns
only when the whole batch is finished. On the GPU backend — the default when the helper
is built, which under Homebrew is always — there is currently **no per-file progress to
report**. A naive callback would sit silent through the entire conversion and then emit
192 events at once.

Two options were considered:

1. **Stream the helper's stdout** with `Popen`, consuming `OK`/`FAIL` lines as they
   arrive. Gives genuine per-file progress on both backends and keeps the two paths
   symmetric. Verified 2026-08-02: the helper already emits each result with an
   unbuffered `FileHandle.standardOutput.write()` under a lock, one line per completed
   file, so **no change to `tools/raw2jpeg-gpu.swift` is required** — only the Python
   side's `capture_output=True` swallows the stream. Lines arrive out of order because
   the helper parallelises internally via `concurrentPerform` — the UI must not assume
   ordering.
2. **Indeterminate progress on GPU.** Cheap, and a visible downgrade on the default path.

**Option 1 is chosen.** Option 2 makes the fast backend feel worse than the slow one,
which is backwards.

Note that on a GPU-backed run, metadata reading is a substantial share of wall-clock (see
the prior spec). Progress must therefore cover two phases — reading, then converting —
or the bar will appear stuck before conversion starts.

### Threading

Conversion runs in a `QThread`. Progress reaches the UI through Qt signals; widgets are
never touched from the worker. Cancellation sets a flag the runner checks **between**
files, so no file is interrupted mid-write and no half-written JPEG can appear. A
cancelled run still writes its manifest for the files it completed.

### Module layout

New package `raw2jpeg/gui/`, importing `runner` and nothing else from the core. The GUI
must not reimplement discovery, naming, or verification — the same rule the GPU backend
already follows, for the same reason.

## Packaging

`make app` assembles:

```
raw2jpeg.app/Contents/
├── Info.plist
├── MacOS/raw2jpeg      ← shell stub execing the venv's Python
└── Resources/icon.icns
```

The formula installs the CLI, the GUI venv, and the compiled GPU helper, then prints a
caveat telling the user to drag the app to Applications. Formulae should not write
outside their prefix, so the copy is the user's action, not the formula's.

A 1024×1024 `icon.png` sits at the repository root. Phase 4 converts it to `icon.icns`
with `sips` and `iconutil`, both of which macOS ships — so no binary artefact is
committed and no dependency is added for it.

### Development workflow

Building a bundle to test a layout change would be intolerable. During development the
GUI runs directly:

```bash
uv run --with PySide6 python -m raw2jpeg.gui
```

This keeps the author's iteration loop at seconds and is the reason `uv` appears in the
project at all — it is a development convenience, not part of what users install. The
Homebrew formula manages its own venv and never invokes `uv`.

## CI

GitHub Actions on `macos-latest`: run `make test`, build the GPU helper, build the app
bundle, and install the formula from the tap to prove it works. There are **no release
artifacts** — the formula builds on the user's machine, so there is nothing to upload.

## Costs and open tensions

- **~110 MB of Qt** enters a project whose headline is "standard library only — no
  Pillow, no rawpy, no pip installs." The CLI keeps that promise; the GUI does not. The
  README must say so plainly rather than let the claim quietly rot.
- PySide6 requires Python ≥ 3.10 (`cp310-abi3` wheels, `<3.15,>=3.10`). macOS ships
  3.9.6. The formula must depend on a `python@3.x` formula; system Python cannot run this.
- Anyone installing via Homebrew is already comfortable with one terminal command. This
  reaches "people who can run `brew install`," not "anyone." That is a smaller audience
  than a notarized download would reach, and it is the honest trade for $0/year.

## Implementation phases

Each phase is independently reviewable. Model assignment reflects how much judgment and
blast radius each carries.

| # | Phase | Model | Rationale |
|---|---|---|---|
| 1 | Progress seam in `runner.py`, streaming in `gpu.py`, tests | **Opus** | The only phase that modifies working, tested code. Must not change CLI behaviour, and the `Popen` streaming change touches subprocess and ordering assumptions. |
| 2 | GUI window, layout, file/folder pickers | **Sonnet** | Standard PySide6. Judgment on layout, but well-trodden ground. |
| 3 | QThread wiring, progress signals, cancellation | **Opus** | Qt threading plus cancellation is genuinely easy to get subtly wrong, and the failure mode is a crash or a corrupt output rather than a visible bug. |
| 4 | `.app` bundle, `make app`, **quarantine verification** | **Haiku** | Mechanical: plist, folder layout, shell stub. The verification step is a documented command with a yes/no answer. |
| 5 | Homebrew formula and tap repo | **Sonnet** | Needs judgment on venv/resource generation and some research into formula conventions. |
| 6 | GitHub Actions workflow | **Sonnet** | Small, but runner and matrix details matter and failures are slow to diagnose. |
| 7 | README and docs updates | **Haiku** | Mechanical once everything above has settled. |

Phase 1 gates 2 and 3. Phase 4 gates 5 — if the quarantine assumption fails, phases 5–7
need redesign before they are worth starting.

## Success criteria

- `make test` passes unchanged; the CLI produces identical output to before, verified
  against the existing suite.
- A user with Homebrew runs one command, drags an app to Applications, double-clicks it,
  and sees no Gatekeeper warning.
- Converting a folder shows progress that moves during both metadata reading and
  conversion, on both backends.
- Cancelling leaves no partial JPEG and writes a manifest covering completed files.
