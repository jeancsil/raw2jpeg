# photoconv

Converts Canon CR2 RAW photos into shareable JPEGs, using macOS's built-in
`sips` tool. Standard library only — no Pillow, no rawpy, no pip installs.

## Why

RAW files can't be texted, posted, or opened by most people, and Google
Photos treats RAW as a second-class citizen. This tool produces JPEG
derivatives that are actually useful for sharing, while leaving the
original RAW files untouched.

## Why JPEG at quality 85

- **JPEG, not HEIC.** The upload target is Google Photos on "Storage
  saver" quality, which transcodes HEIC to JPEG on ingest anyway — so
  uploading HEIC would just spend an extra lossy pass for nothing.
- **q85, not higher.** Storage saver re-encodes at 16 MP regardless of
  what's uploaded, so bytes spent above q85 are largely thrown away.
  Measured against a q100 reference on real sample photos, q85 sits at
  42.3 dB PSNR (>40 dB is generally considered visually lossless), and
  pushing to q95 costs 17% more bytes for a gain too small to see.

Full reasoning and measurements: `docs/specs/2026-08-01-photoconv-design.md`.

## How it works

`sips` is Apple's ImageIO CLI — the same decoder Preview and Photos use —
so it decodes CR2 natively and carries EXIF (capture date, make, model)
through the JPEG transcode. That gets a working RAW pipeline with zero
third-party dependencies.

Each converted file is verified before being counted as a success:
existence, non-zero size, that the output is itself decodable, that its
pixel dimensions match the source (allowing a width/height swap for
rotated images), and that its capture date survived. A file that fails
verification is reported as failed and its partial output is deleted.

## Install

Nothing to install. Requires macOS (for `sips`) and Python 3.

## Usage

```
python3 -m photoconv SRC DST [options]
# or
./bin/photoconv SRC DST [options]
```

```
  --quality N       JPEG quality 1-100 (default: 85)
  --jobs N          parallel workers (default: cpu_count)
  --force           overwrite existing outputs (default: skip them)
  --dry-run         report planned work, write nothing
  --manifest PATH   CSV report location (default: DST/manifest.csv)
  --quiet / --verbose
```

Output files are named `YYYY-MM-DD_ORIGINALSTEM.jpg` (EXIF capture date,
falling back to file mtime if no EXIF date exists, flagged in the
manifest), written flat into DST. Non-RAW files and AppleDouble `._*`
sidecars in SRC are skipped/ignored. Re-running is safe and cheap — an
existing output is skipped unless `--force`. Two different sources that
would produce the same output name fail loudly rather than overwriting
each other.

### Examples

```bash
# See what would happen, without writing anything
./bin/photoconv /Volumes/EOS_DIGITAL/DCIM/100CANON ~/Pictures/2025-camera --dry-run

# Convert a memory card's worth of RAWs
./bin/photoconv /Volumes/EOS_DIGITAL/DCIM/100CANON ~/Pictures/2025-camera

# Re-convert everything at a lower quality
./bin/photoconv /Volumes/EOS_DIGITAL/DCIM/100CANON ~/Pictures/2025-camera --quality 70 --force

# Quiet mode for scripting, custom manifest location
./bin/photoconv ~/raws ~/jpegs --quiet --manifest ~/jpegs/report.csv
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The integration test converts the real sample at `samples/IMG_5489.CR2`
and is skipped automatically if that file isn't present (it's gitignored).
