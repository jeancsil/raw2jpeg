"""Convert one file with `sips`, then verify the result.

Single responsibility: given a source, a destination, and the source's
already-read metadata, produce a JPEG and confirm it is trustworthy before
reporting success. Never leaves a broken partial file behind.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import metadata as metadata_mod

SIPS_BIN = "/usr/bin/sips"

# EXIF orientation values 5-8 involve a 90-degree rotation, so a decoder
# that respects orientation may present width/height swapped relative to
# the sensor's stored pixelWidth/pixelHeight. We don't rely on knowing
# which case we're in (sips' orientation reporting is inconsistent) — per
# spec, dimension verification just needs to allow WxH/HxW swap outright.


@dataclass
class ConvertOutcome:
    status: str  # "converted" or "failed"
    error: str = ""
    dest_bytes: int = 0


def _dims_match(src_w: Optional[int], src_h: Optional[int], dst_w: Optional[int], dst_h: Optional[int]) -> bool:
    if None in (src_w, src_h, dst_w, dst_h):
        return False
    return (dst_w, dst_h) == (src_w, src_h) or (dst_w, dst_h) == (src_h, src_w)


def _cleanup(dest: Path) -> None:
    try:
        if dest.exists():
            dest.unlink()
    except OSError:
        pass


def convert_one(
    source: Path,
    dest: Path,
    quality: int,
    source_meta: metadata_mod.ImageMetadata,
    sips_bin: str = SIPS_BIN,
) -> ConvertOutcome:
    """Convert `source` to `dest` as a JPEG at `quality`, then verify:
    - existence and non-zero size
    - decodability (re-reading the output with `sips -g`)
    - pixel dimensions matching the source (allowing a WxH/HxW swap)
    - capture date preserved, if the source had one to preserve

    The conversion writes to a temporary file alongside the destination and
    is only renamed into place once every check above has passed. The rename
    is atomic, so the destination path either does not exist or holds a fully
    verified image — never a truncated one.

    That property is what makes resuming safe. `runner` skips a source when
    its destination already exists, without re-verifying it; if an
    interrupted run could leave a partial file at the final path, every
    later run would skip it forever and report success over a corrupt image.

    On any verification failure the temporary file is deleted and a failed
    ConvertOutcome is returned with the reason.
    """
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(dest.parent), prefix=f".{dest.stem}.", suffix=".jpg.partial"
        )
        os.close(fd)
        tmp = Path(tmp_name)
    except OSError as exc:
        return ConvertOutcome(status="failed", error=f"could not create temp file: {exc}")

    try:
        proc = subprocess.run(
            [
                sips_bin,
                "-s", "format", "jpeg",
                "-s", "formatOptions", str(quality),
                str(source),
                "--out", str(tmp),
            ],
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        _cleanup(tmp)
        return ConvertOutcome(status="failed", error=f"could not run sips ({sips_bin}): {exc}")

    if proc.returncode != 0:
        _cleanup(tmp)
        return ConvertOutcome(status="failed", error=f"sips conversion failed: {proc.stderr.strip()}")

    if not tmp.exists() or tmp.stat().st_size == 0:
        _cleanup(tmp)
        return ConvertOutcome(status="failed", error="sips reported success but produced no output")

    try:
        dst_meta = metadata_mod.get_metadata(tmp, sips_bin=sips_bin)
    except metadata_mod.MetadataError as exc:
        _cleanup(tmp)
        return ConvertOutcome(status="failed", error=f"output not decodable: {exc}")

    if not _dims_match(source_meta.width, source_meta.height, dst_meta.width, dst_meta.height):
        _cleanup(tmp)
        return ConvertOutcome(
            status="failed",
            error=(
                f"dimension mismatch: source {source_meta.width}x{source_meta.height}, "
                f"output {dst_meta.width}x{dst_meta.height}"
            ),
        )

    # Only require the output to carry a capture date if the source had one
    # to carry through — a source with no EXIF date (mtime-fallback naming
    # case) has nothing for sips to preserve.
    if source_meta.capture_date is not None and dst_meta.capture_date is None:
        _cleanup(tmp)
        return ConvertOutcome(status="failed", error="capture date lost during conversion")

    size = tmp.stat().st_size
    try:
        os.replace(tmp, dest)  # atomic; only verified output ever lands here
    except OSError as exc:
        _cleanup(tmp)
        return ConvertOutcome(status="failed", error=f"could not finalise output: {exc}")

    return ConvertOutcome(status="converted", dest_bytes=size)
