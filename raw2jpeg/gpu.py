"""The optional GPU backend: a thin driver around the compiled Swift helper.

`sips` decodes RAW on the CPU, single-threaded, at roughly 0.24s per file
under parallelism. Core Image's CIRAWFilter runs the same decode on the Metal
device at roughly 0.06s. Apple ships no CLI for Core Image, so `tools/
raw2jpeg-gpu.swift` supplies one and this module drives it.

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
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from . import convert as convert_mod
from . import metadata as metadata_mod

HELPER_NAME = "raw2jpeg-gpu"

# The helper is built by `make build` into bin/ at the repository root, which
# is the parent of this package.
DEFAULT_HELPER = Path(__file__).resolve().parent.parent / "bin" / HELPER_NAME

_LAST_HELPER_PID: Optional[int] = None


def last_helper_pid() -> Optional[int]:
    """PID of the most recently spawned helper. Used to find its temp files."""
    return _LAST_HELPER_PID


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


def _parse_result_line(
    line: str,
    by_dest: Dict[str, Path],
    by_source: Dict[str, Path],
) -> Tuple[Optional[Path], Optional[convert_mod.ConvertOutcome]]:
    """Turn one helper output line into (source, outcome).

    Returns (None, None) for anything unrecognised, so a stray line cannot
    invent an outcome for a file. The wire format is the helper's, unchanged:
    `OK\tdest\tbytes[\t…]` or `FAIL\tsource\treason`.
    """
    parts = line.rstrip("\n").split("\t")
    if parts[0] == "OK" and len(parts) >= 3:
        source = by_dest.get(parts[1])
        if source is not None:
            return source, convert_mod.ConvertOutcome(status="converted", dest_bytes=int(parts[2]))
    elif parts[0] == "FAIL" and len(parts) >= 3:
        source = by_source.get(parts[1], Path(parts[1]))
        return source, convert_mod.ConvertOutcome(status="failed", error=parts[2])
    return None, None


def _drain_without_blocking(stream) -> str:
    """Read what the helper already emitted, without waiting for EOF.

    A terminated helper's pipe can still be held open by a descendant, so a
    plain read() may never return. The data already in it is not optional:
    the helper emits a result only after the output file has been renamed
    into place, so every unread line is a JPEG sitting on disk that would
    otherwise never reach the manifest.
    """
    try:
        os.set_blocking(stream.fileno(), False)
    except (OSError, ValueError):
        return ""
    chunks: List[str] = []
    while True:
        try:
            chunk = stream.read()
        except (BlockingIOError, OSError, ValueError):
            break
        if not chunk:
            break
        chunks.append(chunk)
    return "".join(chunks)


def _remove_orphaned_partials(jobs: List[tuple[Path, Path]], pid: int) -> None:
    """Delete the killed helper's temp files: `.<stem>.<pid>.<idx>.partial`.

    Only this helper's own PID is matched, so a concurrent run's in-flight
    temp files in the same directory are left alone.
    """
    for directory in {dest.parent for _, dest in jobs}:
        try:
            leftovers = list(directory.glob(f".*.{pid}.*.partial"))
        except OSError:
            continue
        for leftover in leftovers:
            try:
                leftover.unlink()
            except OSError:
                pass


def convert_batch(
    jobs: Iterable[tuple[Path, Path]],
    quality: int,
    source_meta: Dict[Path, metadata_mod.ImageMetadata],
    helper: Optional[Path] = None,
    on_result: Optional[Callable[[Path, convert_mod.ConvertOutcome], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> Dict[Path, convert_mod.ConvertOutcome]:
    """Convert every (source, dest) pair in one helper invocation.

    One process handles the whole batch because a CIContext is expensive to
    build and cheap to share; spawning per file would give back most of the
    speedup. The helper parallelises internally across the GPU.

    Returns an outcome per source path. A source the helper never reported on
    is recorded as failed rather than quietly dropped — silence here would
    otherwise read as success to the caller.

    `on_result` is called as each line arrives rather than after the batch, so
    a caller can show live progress; results arrive in the helper's completion
    order, not input order. `should_cancel` is polled after each result and
    kills the helper when it returns True. A cancelled batch returns only what
    the helper actually reported: files it never attempted are absent from the
    result, not recorded as failures.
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

    # Popen rather than run(): results are read as the helper emits them, so a
    # caller sees each file land instead of waiting for the whole batch. The
    # helper drains stdin to EOF before converting anything, so writing the
    # jobs up front cannot deadlock against output we have not read yet.
    try:
        proc = subprocess.Popen(
            [str(binary), "--quality", str(quality)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except OSError as exc:
        for source, _ in jobs:
            outcomes.setdefault(
                source, convert_mod.ConvertOutcome(status="failed", error=f"could not run GPU helper: {exc}")
            )
        return outcomes

    global _LAST_HELPER_PID
    _LAST_HELPER_PID = proc.pid

    try:
        proc.stdin.write("\n".join(lines) + "\n")
        proc.stdin.close()
    except OSError:
        # The helper died before taking its jobs; the sweep below turns that
        # into a failure per file, with stderr as the reason.
        pass

    # The helper reports absolute paths, while `jobs` may hold relative ones.
    # Both lookups go through _abs so results map back to the caller's own
    # Path objects; matching on the raw strings would drop every result.
    by_dest = {_abs(dest): source for source, dest in jobs}
    by_source = {_abs(source): source for source, _ in jobs}

    cancelled = False
    for line in proc.stdout:
        source, outcome = _parse_result_line(line, by_dest, by_source)
        if source is None:
            continue
        outcomes[source] = outcome
        if on_result is not None:
            on_result(source, outcome)
        if should_cancel is not None and should_cancel():
            cancelled = True
            proc.terminate()
            break

    proc.wait()

    if cancelled:
        # The helper converts many files at once, so by the time it dies it
        # has usually reported several more than we had read. Those files are
        # already on disk; dropping their lines would leave JPEGs that the
        # manifest never mentions.
        trailing = _drain_without_blocking(proc.stdout)
        for line in trailing.splitlines(keepends=True):
            if not line.endswith("\n"):
                break  # truncated by the kill; not a result we can trust
            source, outcome = _parse_result_line(line, by_dest, by_source)
            if source is None or source in outcomes:
                continue
            outcomes[source] = outcome
            if on_result is not None:
                on_result(source, outcome)

        # stderr is deliberately not read: the pipe can outlive the process,
        # and a cancelled run has nothing to report from it anyway. The temp
        # files the helper was mid-write on are ours to clean up.
        _close_quietly(proc)
        _remove_orphaned_partials(jobs, proc.pid)
        return outcomes

    stderr_text = proc.stderr.read()
    _close_quietly(proc)

    # Anything the helper did not account for. If it died partway through,
    # stderr carries the reason and is worth surfacing.
    if proc.returncode != 0 and stderr_text.strip():
        tail = stderr_text.strip().splitlines()[-1]
        missing_error = f"GPU helper exited {proc.returncode}: {tail}"
    else:
        missing_error = "GPU helper returned no result for this file"

    for source, _ in jobs:
        outcomes.setdefault(source, convert_mod.ConvertOutcome(status="failed", error=missing_error))

    return outcomes


def _close_quietly(proc: "subprocess.Popen") -> None:
    for stream in (proc.stdout, proc.stderr, proc.stdin):
        try:
            if stream is not None and not stream.closed:
                stream.close()
        except OSError:
            pass
