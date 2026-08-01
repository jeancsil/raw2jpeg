# photoconv — RAW to shareable JPEG converter

**Date:** 2026-08-01
**Status:** Approved, ready for implementation

## Problem

192 Canon CR2 files (~25 MB each, 4.0 GB total) sit on an EOS_DIGITAL card, shot on a
Canon EOS 1300D at 5184×3456 (18 MP). They are RAW-only — there are no in-camera JPEGs,
so the CR2s are the sole copy.

CR2 is close to useless for sharing: it cannot be texted or posted, most people cannot
open it, and Google Photos treats RAW as a second-class citizen (it stores the RAW and
generates a preview, but does not offer real editing).

The goal is to produce **shareable** derivatives at reasonable size. Cloud quota is a
secondary concern, not the driver.

## Constraints from the destination

The user's Google Photos backup quality is **Storage saver**. This materially shaped two
decisions:

- **Format is JPEG, not HEIC.** Storage saver transcodes HEIC to JPEG on ingest, so
  uploading HEIC would spend an extra lossy pass and discard HEIC's efficiency for
  nothing. JPEG is also the format that actually opens everywhere, which is what
  "useful for sharing" means.
- **Quality is not worth maximizing.** Storage saver re-encodes at 16 MP regardless, so
  bytes spent on q95 locally are largely thrown away on upload.

Also relevant: Google locked down the Photos API in March 2025 so third-party apps only
see media they themselves created. Any feature that reads or audits the existing library
is off the table. This tool does not touch Google Photos; upload stays manual.

## Quality decision

Measured on `IMG_5489.CR2`, comparing each quality level against a q100 reference
(mean absolute error and PSNR; >40 dB is generally considered visually lossless):

| Quality | Size | 192 files | PSNR |
|---|---|---|---|
| q70 | 2.8 MB | ~540 MB | 40.9 dB |
| **q85** | **4.1 MB** | **~790 MB** | **42.3 dB** |
| q95 | 4.8 MB | ~920 MB | 43.2 dB |
| q100 | 16.4 MB | 3.1 GB | ∞ |

The ladder is remarkably flat for this material. q85 → q95 costs 17% more bytes for
+0.9 dB, which is invisible. 100% crops of faces, fine detail (grass), and smooth
gradient (sky) showed no discernible difference even at q70.

**Default: q85, full 18 MP resolution.** Configurable via `--quality`.

## Approach

Python CLI, **standard library only**, shelling out to `sips`.

`sips` (`/usr/bin/sips`) is a thin CLI over Apple's ImageIO framework — the same decoder
stack Preview and Photos use — so it decodes CR2 natively. This gives a zero-dependency
pipeline, which is unusual for RAW work (the alternative is LibRaw/dcraw via `rawpy`).

Rejected alternatives:
- **Shell script** — fine for the happy path, but error isolation across 192 files and
  verification logic get clunky, and it is awkward to test.
- **Python + rawpy/LibRaw** — gives control over demosaicing and white balance and is
  cross-platform, but adds heavyweight deps, runs slower, and would require hand-rolling
  EXIF preservation since Pillow handles it poorly. Overkill unless RAW rendering needs
  tuning; Apple's decoder output is good.

**Verified during design:** EXIF survives `sips` transcoding — capture date, camera make,
and model all carry through. This was the critical silent risk. Had dates been stripped,
all 192 photos would land in Google Photos sorted by upload date rather than July 2025,
wrecking the timeline.

## CLI

```
photoconv SRC DST [options]

  --quality N       JPEG quality 1-100 (default: 85)
  --jobs N          parallel workers (default: cpu_count, 10 on this machine)
  --force           overwrite existing outputs (default: skip them)
  --dry-run         report planned work, write nothing
  --manifest PATH   CSV report location (default: DST/manifest.csv)
  --quiet / --verbose
```

## Behaviour

**Non-destructive by construction.** Sources are opened read-only and never deleted or
modified. The tool refuses to run if DST is equal to, or nested inside, SRC.

**Idempotent and resumable.** An existing output is skipped unless `--force`. An
interrupted run over 192 files resumes cheaply.

**Output naming.** `2025-07-11_IMG_5489.jpg` — the EXIF capture date, then the original
stem. Sorts chronologically in any file browser and survives a Google Photos export
round-trip. Falls back to file mtime when EXIF has no date, flagged in the manifest.
Output is a **flat directory**; date prefixes make subfolders unnecessary.

**Parallelism.** `cpu_count` workers. Serial runtime is ~16 min for 192 files; parallel
should land near ~2 min.

**Per-file failure isolation.** One corrupt or unreadable CR2 must not kill the batch.
Errors are collected, reported at the end, and cause a non-zero exit code.

**Verification after each conversion** — the failure mode that would hurt most here is a
silently empty or truncated JPEG that looks like success. Each output is checked for:
- existence and non-zero size
- decodability (`sips -g` round-trip)
- pixel dimensions matching the source (accounting for EXIF orientation)
- capture date present

A file failing verification is reported as a failure, and its partial output removed.

**Manifest.** CSV with: source path, dest path, source bytes, dest bytes, compression
ratio, status (`converted` / `skipped` / `failed`), and error message.

## Module layout

Small units with single responsibilities, each testable in isolation:

- `photoconv/metadata.py` — read capture date and dimensions from an image via `sips`;
  parse its output format.
- `photoconv/naming.py` — derive output filename from source path and capture date.
- `photoconv/convert.py` — convert one file, then verify it.
- `photoconv/runner.py` — discovery, skip/force logic, parallel orchestration, manifest.
- `photoconv/cli.py` — argument parsing and wiring.
- `tests/` — unit tests for naming, metadata parsing, manifest, and skip/force logic;
  one integration test against a real CR2, skipped when no sample is present.

## Edge cases

- Missing EXIF date → fall back to mtime, flag in manifest.
- Portrait orientation → dimension check must account for EXIF rotation.
- Non-RAW files in SRC → skip, with a notice.
- AppleDouble `._*` sidecar files (present on this card) → ignore.
- Output name collision → fail loudly rather than silently overwrite.
- `sips` missing or SRC unreadable (card ejected mid-run) → fail clearly.

## Out of scope

- Uploading to Google Photos (API restricted since March 2025; upload stays manual).
- Deleting or moving originals.
- RAW rendering adjustments (exposure, white balance).
- HEIC output — wrong choice for a Storage saver destination.

---

## Addendum: GPU backend (added after baseline)

### Why a second backend at all

`sips` decodes RAW on the CPU, single-threaded. Measured at `0.33s real /
0.24s user / 0.08s sys` per file, it barely touches the GPU. Parallelising
it plateaued at ~2x on this M4 rather than the ~10x the core count suggests,
because the chip is 4 performance + 6 efficiency cores and RAW decode
saturates the performance cores first.

Core Image's `CIRAWFilter` runs the same decode on the Metal device. Apple
ships no command-line tool for it, so `tools/photoconv-gpu.swift` supplies
one.

An earlier hypothesis — that the parallel plateau meant the GPU was already
saturated — was wrong, and the timing above is what disproved it.

### Measurements

Per-file conversion:

| Backend | per file | 192 files |
|---|---|---|
| `sips` serial | 0.47s | ~90s |
| `sips` parallel | 0.24s | ~46s |
| Core Image, serial | 0.32s | ~61s |
| Core Image, parallel | 0.061s | ~12s |

End-to-end, including metadata reads and manifest (12 files): sips 4.53s,
gpu 1.70s. Full library of 192 files: 25.5s, 4.18 GB -> 0.55 GB (7.65x).

The end-to-end gain is 2.7x rather than the 4x the conversion numbers alone
suggest, because reading source metadata still spawns `sips -g` once per
file on both paths. That loop was serial and accounted for over half the
wall-clock of a GPU run; parallelising it is what brought 2.31s down to
1.70s. Folding metadata reads into the helper would remove the rest, and is
the obvious next optimisation if it ever matters.

### Quality re-validation on the Core Image encoder

The q85 decision was made by measuring `sips` output, and Core Image is a
different JPEG encoder, so the decision was re-measured rather than assumed.
PSNR is measured against *each backend's own* q100, which isolates JPEG
encode loss from the fact that the two RAW decoders differ.

| q | sips MB | sips PSNR | gpu MB | gpu PSNR |
|---|---|---|---|---|
| 95 | 2.70 | 45.77 | 2.46 | 46.93 |
| 90 | 2.43 | 45.60 | 2.23 | 46.71 |
| 85 | 2.28 | 45.37 | 2.08 | 46.33 |
| 80 | 1.72 | 45.09 | 1.54 | 46.00 |
| 75 | 1.60 | 44.91 | 1.44 | 45.74 |

(IMG_5274; the other two samples show the same shape.)

The ladder is flat on both backends — q95 to q75 costs under 1 dB — so q85
remains in the same sweet spot. GPU files are 6-7% smaller at equal nominal
quality while matching or beating sips on PSNR, so the smaller output is a
more efficient encoder, not a cheaper one. **q85 stands as the default on
both backends.**

Cross-backend decode PSNR at q100 is 35-48 dB, i.e. the two decoders
genuinely render RAW differently (demosaic, noise reduction). Both are
legitimate; this is why quality was never compared across backends.

### Design decisions

**The helper is a pure conversion engine.** Discovery, naming, skip/force
and the manifest stay in `runner`. The backend cannot change which files are
converted or what they are named — only how fast the pixels move.

**Verification happens inside the helper, before the rename.** The helper
receives the source's expected dimensions and a date-required flag per job,
so the full check runs before the output is moved into place. Verifying on
the Python side afterwards would leave a window where an unverified file
sits at the destination — and since `runner` skips existing destinations
without rechecking them, that is the same failure the atomic write already
guards against.

**Backend selection never downgrades silently.** `--backend gpu` errors if
the helper is unavailable instead of falling back, and `auto` prints which
backend it chose. A silent fallback to `sips` is indistinguishable from the
GPU build having made no difference.

**Paths on the wire are absolute.** Swift's `URL(fileURLWithPath:)` resolves
relative paths against the working directory and echoes them back absolute.
Keying results on the raw strings made a full run report every file as
"no result" while all 192 had actually converted — the manifest disagreed
with the disk. Regression tests cover both the success and failure branches.

**A file the helper never reports on is a failure, not a success.** Silence
from a crashed helper must never read as success, since the originals may be
deleted afterwards.
