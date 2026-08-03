# raw2jpeg

Converts Canon CR2 RAW photos into shareable JPEGs, using macOS's built-in
`sips` tool. The CLI uses standard library only — no Pillow, no rawpy, no pip installs.

An optional GPU backend converts about 2.7x faster end-to-end. It needs a
one-line `make build` and nothing from Homebrew or pip.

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

Full reasoning and measurements: `docs/specs/2026-08-01-raw2jpeg-design.md`.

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

## Backends

| Backend | Engine | Needs | Speed (192 files) |
|---|---|---|---|
| `sips` | Apple's ImageIO CLI, CPU | nothing | ~70s |
| `gpu`  | Core Image / Metal | `make build` | ~26s |

`sips` is a command-line tool Apple ships. Core Image is a *framework* —
Apple ships no CLI for it, so `tools/raw2jpeg-gpu.swift` is a small helper
that exposes it, compiled by `make build` into `bin/raw2jpeg-gpu`.

The helper is a pure conversion engine: discovery, naming, skip/force and
the manifest all stay in Python, so the backend changes only how fast the
pixels move, never which files are converted or what they're called.

`--backend auto` (the default) uses the GPU helper when it's built and
`sips` otherwise, printing which one it chose. `--backend gpu` fails loudly
rather than silently falling back, so a run that claims GPU really used it.

Both backends produce the same output size and quality at a given `--quality`
to within a few percent; measurements are in the design spec.

## GUI

`raw2jpeg.app` is a native macOS application with:
- File and folder selection (browse)
- Quality slider (1–100, default 85)
- Real-time progress bar during conversion
- Results summary with success/failure counts and output location

To run the GUI from source during development:

```bash
make gui
```

The GUI requires PySide6, which is installed automatically by the Homebrew formula.

## Building from source

Nothing to install for the `sips` backend — it needs only macOS and Python 3,
both already present.

```bash
make deps    # check the toolchain
make build   # compile the optional GPU helper (needs Xcode CLT)
make test    # run the test suite
make help    # list targets
```

`make build` needs `swiftc`, from Xcode Command Line Tools
(`xcode-select --install`). If you skip it, everything still works on the
`sips` backend.

## Usage

```
python3 -m raw2jpeg SRC DST [options]
# or
./bin/raw2jpeg SRC DST [options]
```

```
  --quality N       JPEG quality 1-100 (default: 85)
  --backend B       auto | gpu | sips (default: auto)
  --jobs N          parallel workers, sips backend (default: cpu_count)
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
./bin/raw2jpeg /Volumes/EOS_DIGITAL/DCIM/100CANON ~/Pictures/2025-camera --dry-run

# Convert a memory card's worth of RAWs
./bin/raw2jpeg /Volumes/EOS_DIGITAL/DCIM/100CANON ~/Pictures/2025-camera

# Re-convert everything at a lower quality
./bin/raw2jpeg /Volumes/EOS_DIGITAL/DCIM/100CANON ~/Pictures/2025-camera --quality 70 --force

# Quiet mode for scripting, custom manifest location
./bin/raw2jpeg ~/raws ~/jpegs --quiet --manifest ~/jpegs/report.csv
```

## Tests

```bash
make test
# or: python3 -m unittest discover -s tests -v
```

The integration test converts the real sample at `samples/IMG_5489.CR2`
and is skipped automatically if that file isn't present (it's gitignored).

## License

MIT — see [LICENSE](LICENSE).
