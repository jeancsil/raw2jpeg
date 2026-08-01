"""The optional GPU backend: a thin driver around the compiled Swift helper.

`sips` decodes RAW on the CPU, single-threaded, at roughly 0.24s per file
under parallelism. Core Image's CIRAWFilter runs the same decode on the Metal
device at roughly 0.06s. Apple ships no CLI for Core Image, so `tools/
photoconv-gpu.swift` supplies one and this module drives it.

The helper is a pure conversion engine. Discovery, naming, skip/force and the
manifest all stay in `runner`, so switching backends cannot change which files
are converted or what they are called — only how fast the pixels move.

Verification, including the atomic rename, happens inside the helper rather
than here; see the comment at the top of the Swift source for why.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from . import convert as convert_mod
from . import metadata as metadata_mod

HELPER_NAME = "photoconv-gpu"

# The helper is built by `make build` into bin/ at the repository root, which
# is the parent of this package.
DEFAULT_HELPER = Path(__file__).resolve().parent.parent / "bin" / HELPER_NAME


def helper_path() -> Optional[Path]:
    """Locate the compiled helper: the build output first, then $PATH."""
    if DEFAULT_HELPER.exists():
        return DEFAULT_HELPER
    found = shutil.which(HELPER_NAME)
    return Path(found) if found else None


def is_available() -> bool:
    """True when a compiled helper exists and reports a usable Metal device.

    Probing rather than assuming matters because the binary may have been
    built on a machine with a GPU this one does not have.
    """
    helper = helper_path()
    if helper is None:
        return False
    try:
        proc = subprocess.run([str(helper), "--probe"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _job_line(source: Path, dest: Path, meta: metadata_mod.ImageMetadata) -> str:
    needs_date = "1" if meta.capture_date is not None else "0"
    # Absolute paths on the wire. Swift's URL(fileURLWithPath:) resolves a
    # relative path against the working directory and echoes it back
    # absolute, so sending "out/x.jpg" would come back as "/…/out/x.jpg" and
    # match nothing when the results are keyed by destination.
    return f"{_abs(source)}\t{_abs(dest)}\t{meta.width}\t{meta.height}\t{needs_date}"


def _abs(path: Path) -> str:
    """Absolute path without requiring the file to exist (destinations do not yet)."""
    return str(Path(os.path.abspath(path)))


def convert_batch(
    jobs: Iterable[tuple[Path, Path]],
    quality: int,
    source_meta: Dict[Path, metadata_mod.ImageMetadata],
    helper: Optional[Path] = None,
) -> Dict[Path, convert_mod.ConvertOutcome]:
    """Convert every (source, dest) pair in one helper invocation.

    One process handles the whole batch because a CIContext is expensive to
    build and cheap to share; spawning per file would give back most of the
    speedup. The helper parallelises internally across the GPU.

    Returns an outcome per source path. A source the helper never reported on
    is recorded as failed rather than quietly dropped — silence here would
    otherwise read as success to the caller.
    """
    jobs = list(jobs)
    outcomes: Dict[Path, convert_mod.ConvertOutcome] = {}
    if not jobs:
        return outcomes

    binary = helper or helper_path()
    if binary is None:
        return {
            source: convert_mod.ConvertOutcome(status="failed", error="GPU helper not built (run: make build)")
            for source, _ in jobs
        }

    lines: List[str] = []
    for source, dest in jobs:
        meta = source_meta.get(source)
        if meta is None or meta.width is None or meta.height is None:
            outcomes[source] = convert_mod.ConvertOutcome(
                status="failed", error="source dimensions unknown; cannot verify output"
            )
            continue
        lines.append(_job_line(source, dest, meta))

    if not lines:
        return outcomes

    try:
        proc = subprocess.run(
            [str(binary), "--quality", str(quality)],
            input="\n".join(lines) + "\n",
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        for source, _ in jobs:
            outcomes.setdefault(
                source, convert_mod.ConvertOutcome(status="failed", error=f"could not run GPU helper: {exc}")
            )
        return outcomes

    # The helper reports absolute paths, while `jobs` may hold relative ones.
    # Both lookups go through _abs so results map back to the caller's own
    # Path objects; matching on the raw strings would drop every result.
    by_dest = {_abs(dest): source for source, dest in jobs}
    by_source = {_abs(source): source for source, _ in jobs}

    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if parts[0] == "OK" and len(parts) >= 3:
            source = by_dest.get(parts[1])
            if source is not None:
                outcomes[source] = convert_mod.ConvertOutcome(
                    status="converted", dest_bytes=int(parts[2])
                )
        elif parts[0] == "FAIL" and len(parts) >= 3:
            source = by_source.get(parts[1], Path(parts[1]))
            outcomes[source] = convert_mod.ConvertOutcome(status="failed", error=parts[2])

    # Anything the helper did not account for. If it died partway through,
    # stderr carries the reason and is worth surfacing.
    if proc.returncode != 0 and proc.stderr.strip():
        tail = proc.stderr.strip().splitlines()[-1]
        missing_error = f"GPU helper exited {proc.returncode}: {tail}"
    else:
        missing_error = "GPU helper returned no result for this file"

    for source, _ in jobs:
        outcomes.setdefault(source, convert_mod.ConvertOutcome(status="failed", error=missing_error))

    return outcomes
