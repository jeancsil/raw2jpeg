"""Read capture date and pixel dimensions from an image via `sips`.

Single responsibility: shell out to `sips -g ...` and turn its text output
into a small typed structure. No filesystem writes happen here.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

SIPS_BIN = "/usr/bin/sips"

# `sips -g` prints "YYYY:MM:DD HH:MM:SS" for the "creation" field (EXIF-style).
_DATE_FORMAT = "%Y:%m:%d %H:%M:%S"


class MetadataError(Exception):
    """Raised when `sips` cannot be run, or returns nothing usable."""


@dataclass
class ImageMetadata:
    capture_date: Optional[datetime]
    width: Optional[int]
    height: Optional[int]
    orientation: Optional[int]


def parse_sips_get_output(output: str) -> dict:
    """Parse the text produced by `sips -g key1 -g key2 ... FILE`.

    Format: a first line with the filename, then one indented
    "  key: value" line per requested key. A value of "<nil>" means the
    field is absent from the file and is mapped to None.

    Feeding this an empty string (e.g. `sips` warned to stderr and printed
    nothing on stdout, which happens for a missing/unreadable file) yields
    an empty dict.
    """
    lines = output.splitlines()
    if not lines:
        return {}

    fields: dict = {}
    for line in lines[1:]:
        stripped = line.strip()
        if not stripped or ":" not in stripped:
            continue
        key, _, value = stripped.partition(":")
        key = key.strip()
        value = value.strip()
        fields[key] = None if value == "<nil>" else value
    return fields


def _parse_date(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.strptime(value, _DATE_FORMAT)
    except ValueError:
        return None


def _parse_int(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def get_metadata(path: Path, sips_bin: str = SIPS_BIN) -> ImageMetadata:
    """Read capture date, pixel dimensions, and orientation for `path`.

    Raises MetadataError if `sips` fails to run, exits non-zero, or produces
    no parseable output at all (e.g. the file does not exist: `sips -g`
    exits 0 but writes only a warning to stderr and nothing to stdout).
    """
    try:
        proc = subprocess.run(
            [
                sips_bin,
                "-g", "creation",
                "-g", "pixelWidth",
                "-g", "pixelHeight",
                "-g", "orientation",
                str(path),
            ],
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        raise MetadataError(f"could not run sips ({sips_bin}): {exc}") from exc

    if proc.returncode != 0:
        raise MetadataError(
            f"sips failed reading {path} (exit {proc.returncode}): {proc.stderr.strip()}"
        )

    fields = parse_sips_get_output(proc.stdout)
    if not fields:
        detail = proc.stderr.strip() or "no metadata returned"
        raise MetadataError(f"sips returned no usable metadata for {path}: {detail}")

    return ImageMetadata(
        capture_date=_parse_date(fields.get("creation")),
        width=_parse_int(fields.get("pixelWidth")),
        height=_parse_int(fields.get("pixelHeight")),
        orientation=_parse_int(fields.get("orientation")),
    )
