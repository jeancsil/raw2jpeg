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
