"""Derive an output filename from a source path and its capture date.

Single responsibility: pure name derivation. No filesystem writes, no
knowledge of `sips`, no collision handling (that is a cross-file concern
that belongs to the runner, which sees all sources at once).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

_NAME_DATE_FORMAT = "%Y-%m-%d"


@dataclass
class NameResult:
    filename: str
    date_source: str  # "exif" or "mtime"


def effective_date(capture_date: Optional[datetime], source: Path) -> tuple[datetime, str]:
    """Return (date, source_kind). Falls back to file mtime when there is no
    EXIF capture date, per spec: "Falls back to file mtime when EXIF has no
    date, flagged in the manifest."
    """
    if capture_date is not None:
        return capture_date, "exif"
    mtime = datetime.fromtimestamp(source.stat().st_mtime)
    return mtime, "mtime"


def output_filename(source: Path, capture_date: Optional[datetime]) -> NameResult:
    """`YYYY-MM-DD_ORIGINALSTEM.jpg` — capture date first so a flat directory
    of output sorts chronologically; original stem keeps traceability back
    to the source.
    """
    date, date_source = effective_date(capture_date, source)
    filename = f"{date.strftime(_NAME_DATE_FORMAT)}_{source.stem}.jpg"
    return NameResult(filename=filename, date_source=date_source)
