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
import tempfile
import time
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from . import convert as convert_mod
from . import metadata as metadata_mod

HELPER_NAME = "raw2jpeg-gpu"

# The helper is built by `make build` into bin/ at the repository root, which
# is the parent of this package.
DEFAULT_HELPER = Path(__file__).resolve().parent.parent / "bin" / HELPER_NAME

_LAST_HELPER_PID: Optional[int] = None

# How long a terminated helper is given to die before it is killed outright.
# Module-level so the escalation can be exercised without a real 30s wait.
_TERMINATE_GRACE_SECONDS = 5.0

# How long _drain_without_blocking retries a not-yet-available read before
# concluding nothing more is coming. Module-level for the same reason.
_DRAIN_GRACE_SECONDS = 0.2


def last_helper_pid() -> Optional[int]:
    """PID of the most recently spawned helper. Used to find its temp files."""
    return _LAST_HELPER_PID


def helper_path() -> Optional[Path]:
    """Locate the compiled helper: an explicit override, then the build
    output, then $PATH.

    Bundled launches (Homebrew's .app, `make app`) bake an absolute path
    into $RAW2JPEG_GPU_HELPER because a Finder-launched process inherits
    launchd's bare PATH and can't find a Homebrew-installed helper via
    `which`.
    """
    override = os.environ.get("RAW2JPEG_GPU_HELPER")
    if override and Path(override).exists():
        return Path(override)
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

    The read goes through the text stream rather than os.read() on the raw
    fd, which looks like the tidier way to get well-defined non-blocking
    semantics but silently recovers nothing: line iteration in convert_batch
    fills the TextIOWrapper's decoded buffer a chunk at a time, so after one
    line is consumed the *rest of the chunk* is held in Python, not in the
    pipe. Measured on 3.9 and 3.14, os.read() returned b"" while the wrapper
    returned the four pending results.

    "Nothing left to read" is spelled differently per version, and both
    spellings must be caught: 3.14 raises BlockingIOError, while 3.13 and
    earlier hand the raw layer's None into the decoder, which raises
    TypeError("can't concat NoneType to bytes"). Catching only the 3.14
    spelling crashed the whole cancel path on every older interpreter.

    Either spelling means "nothing *right now*", not "nothing ever": the
    burst can be written by a descendant the terminated helper forked (the
    wire script's `cat`), which keeps the pipe open and can still be mid-write
    when this runs. Under load that descendant may not get scheduled before
    the first read attempt, so a single BlockingIOError/TypeError is retried
    for up to _DRAIN_GRACE_SECONDS before giving up — confirmed against a
    reproduction that lost the trailing results ~10% of the time under CPU
    contention with no retry, and 0% with it.
    """
    try:
        os.set_blocking(stream.fileno(), False)
    except (OSError, ValueError):
        return ""
    chunks: List[str] = []
    deadline = time.monotonic() + _DRAIN_GRACE_SECONDS
    while True:
        try:
            chunk = stream.read()
        except (BlockingIOError, TypeError):
            if time.monotonic() >= deadline:
                break
            time.sleep(0.005)
            continue
        except (OSError, ValueError):
            break
        if not chunk:
            break
        chunks.append(chunk)
    return "".join(chunks)


def _wait_or_kill(proc: "subprocess.Popen") -> None:
    """Reap a terminated helper, escalating to SIGKILL if it ignores SIGTERM.

    A bare wait() here would block forever if the signal does not take — the
    helper wedged in a syscall, or a future signal handler — which from the
    GUI is a Cancel button that never returns.
    """
    try:
        proc.wait(timeout=_TERMINATE_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _read_and_close(handle) -> str:
    """Read a temp file from the start and close it, tolerating a closed fd."""
    try:
        handle.seek(0)
        return handle.read()
    except (OSError, ValueError):
        return ""
    finally:
        _close_stream(handle)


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
    #
    # stderr goes to a temp file, not a pipe. run() used communicate(), which
    # drains both pipes concurrently; streaming stdout cannot, because stderr
    # is only read once the stdout loop ends. A pipe holds 16-64 KB on macOS,
    # so enough stderr mid-batch (CoreImage/Metal warnings on a large batch,
    # not the helper's own writes) would block the helper's stderr write, and
    # a blocked helper stops writing stdout too: our loop would never see EOF
    # and the run would hang with no way to cancel. A temp file has no
    # fixed-size buffer to fill, so the bound disappears entirely.
    stderr_file = tempfile.TemporaryFile(mode="w+")
    try:
        proc = subprocess.Popen(
            [str(binary), "--quality", str(quality)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr_file,
            text=True,
        )
    except OSError as exc:
        _close_stream(stderr_file)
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

    if cancelled:
        _wait_or_kill(proc)
    else:
        # No terminate was sent, so this is the helper finishing normally; it
        # must be allowed to take as long as the batch takes.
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

        # stderr is deliberately not read: a cancelled run has nothing to
        # report from it, since every file it did convert is accounted for
        # above and the rest were never attempted. The temp files the helper
        # was mid-write on are ours to clean up.
        _close_quietly(proc)
        _close_stream(stderr_file)
        _remove_orphaned_partials(jobs, proc.pid)
        return outcomes

    stderr_text = _read_and_close(stderr_file)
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


def _close_stream(stream) -> None:
    try:
        if stream is not None and not stream.closed:
            stream.close()
    except (OSError, ValueError):
        pass


def _close_quietly(proc: "subprocess.Popen") -> None:
    for stream in (proc.stdout, proc.stderr, proc.stdin):
        _close_stream(stream)
