"""Argument parsing and wiring."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import runner


def _quality_type(value: str) -> int:
    try:
        quality = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"quality must be an integer, got {value!r}")
    if not (1 <= quality <= 100):
        raise argparse.ArgumentTypeError(f"quality must be between 1 and 100, got {quality}")
    return quality


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="photoconv",
        description="Convert RAW photos to shareable JPEGs via macOS sips.",
    )
    parser.add_argument("src", type=Path, help="source directory containing RAW files")
    parser.add_argument("dst", type=Path, help="destination directory for JPEG output")
    parser.add_argument("--quality", type=_quality_type, default=85, help="JPEG quality 1-100 (default: 85)")
    parser.add_argument(
        "--jobs", type=int, default=os.cpu_count() or 1,
        help="parallel workers (default: cpu_count)",
    )
    parser.add_argument(
        "--backend", choices=["auto", "gpu", "sips"], default="auto",
        help=(
            "conversion engine: 'gpu' uses the compiled Core Image helper (~4x faster, "
            "needs `make build`), 'sips' uses the macOS CLI with no dependencies, "
            "'auto' picks gpu when available (default: auto)"
        ),
    )
    parser.add_argument("--force", action="store_true", help="overwrite existing outputs (default: skip them)")
    parser.add_argument("--dry-run", action="store_true", help="report planned work, write nothing")
    parser.add_argument(
        "--manifest", type=Path, default=None,
        help="CSV report location (default: DST/manifest.csv)",
    )
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument("--quiet", action="store_true", help="suppress per-file output")
    verbosity.add_argument("--verbose", action="store_true", help="print extra detail (skips, fallbacks)")
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.src.exists():
        parser.error(f"SRC does not exist: {args.src}")
    if not args.src.is_dir():
        parser.error(f"SRC is not a directory: {args.src}")
    if args.jobs < 1:
        parser.error(f"--jobs must be >= 1, got {args.jobs}")

    try:
        return runner.run(
            src=args.src,
            dst=args.dst,
            quality=args.quality,
            jobs=args.jobs,
            backend=args.backend,
            force=args.force,
            dry_run=args.dry_run,
            manifest_path=args.manifest,
            quiet=args.quiet,
            verbose=args.verbose,
        )
    except ValueError as exc:
        parser.error(str(exc))
        return 2  # unreachable: parser.error() exits, but keeps type checkers happy
    except FileNotFoundError as exc:
        print(f"photoconv: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
