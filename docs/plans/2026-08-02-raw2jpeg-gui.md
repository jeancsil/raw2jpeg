# raw2jpeg GUI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship a double-clickable macOS GUI for raw2jpeg, installable via a personal Homebrew tap, without paying for Apple notarization.

**Architecture:** `runner.run()` gains an optional progress callback and cancellation predicate; console printing becomes one implementation of that callback rather than a special case. A new `raw2jpeg/gui/` package drives the same runner from a `QThread`, receiving progress through Qt signals. A `make app` target assembles an unsigned `.app` bundle locally — locally-built apps carry no `com.apple.quarantine` attribute, so Gatekeeper never blocks them.

**Tech Stack:** Python 3.10+, PySide6 (Qt), existing `sips`/Core Image backends, `sips` + `iconutil` for icon generation, Homebrew formula, GitHub Actions.

**Spec:** `docs/specs/2026-08-02-raw2jpeg-gui-design.md`

## Global Constraints

- **The CLI's behaviour must not change.** `make test` passes unchanged at every commit.
- **PySide6 requires Python `>=3.10,<3.15`.** macOS system Python is 3.9.6 and cannot be used. The formula depends on a `python@3.x` formula.
- **The GUI imports only `raw2jpeg.runner` and `raw2jpeg.progress`** from the core. It must never reimplement discovery, naming, verification, or the manifest — the same rule `gpu.py` already follows.
- **No signing, no notarization.** Distribution correctness depends on the bundle being assembled on the user's machine.
- **Widgets are never touched from a worker thread.** All UI updates cross into the main thread via Qt signals.
- **Cancellation happens between files, never mid-write.** A cancelled run still writes a manifest covering completed files.
- Standard-library-only remains true for the CLI. It is *not* true for the GUI, and the README must say so.

## File Structure

**Create:**
| Path | Responsibility |
|---|---|
| `raw2jpeg/progress.py` | Progress event types + the console reporter. No Qt, no filesystem. |
| `raw2jpeg/gui/__init__.py` | Package marker |
| `raw2jpeg/gui/__main__.py` | `python -m raw2jpeg.gui` entry point |
| `raw2jpeg/gui/worker.py` | QThread wrapper: runs `runner.run`, re-emits events as Qt signals |
| `raw2jpeg/gui/window.py` | The single window: pickers, slider, progress, results |
| `packaging/Info.plist` | Bundle metadata |
| `packaging/launcher.sh` | `Contents/MacOS/raw2jpeg` stub |
| `packaging/raw2jpeg.rb` | Homebrew formula (copied to the tap repo) |
| `.github/workflows/ci.yml` | Tests + bundle build |
| `tests/test_progress.py` | Event types and console reporter |

**Modify:** `raw2jpeg/runner.py` (progress + cancel), `raw2jpeg/gpu.py` (streaming + cancel), `Makefile` (`gui`, `app`, `icon`), `README.md`, `.gitignore`, `tests/test_runner.py`.

---

### Task 1: Progress event types and console reporter

**Model: Sonnet** — pure data types plus a reporter whose output is pinned by tests. No blast radius.

**Files:**
- Create: `raw2jpeg/progress.py`
- Test: `tests/test_progress.py`

**Interfaces produced** (every later task depends on these exact names):

```python
Event = Union[Scanning, MetadataRead, Planned, FileDone, Done]
ProgressCallback = Callable[[Event], None]
ShouldCancel = Callable[[], bool]
```

- [ ] **Step 1: Write failing test** — `tests/test_progress.py`

```python
import io
import unittest
from pathlib import Path

from raw2jpeg import progress


class EventTests(unittest.TestCase):
    def test_events_are_immutable(self):
        event = progress.Scanning(raw_count=192, non_raw_count=3)
        with self.assertRaises(Exception):
            event.raw_count = 5

    def test_file_done_defaults_error_to_empty(self):
        event = progress.FileDone(
            index=1, total=2, source=Path("/a.CR2"),
            dest=Path("/b.jpg"), status="converted",
        )
        self.assertEqual(event.error, "")


class ConsoleReporterTests(unittest.TestCase):
    def _reporter(self, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        return progress.ConsoleReporter(stdout=out, stderr=err, **kwargs), out, err

    def test_converted_line_matches_legacy_format(self):
        reporter, out, _ = self._reporter()
        reporter(progress.FileDone(
            index=1, total=1, source=Path("/x/IMG_1.CR2"),
            dest=Path("/y/2025-01-01_IMG_1.jpg"), status="converted",
        ))
        self.assertEqual(out.getvalue(), "converted: IMG_1.CR2 -> 2025-01-01_IMG_1.jpg\n")

    def test_failed_line_goes_to_stderr(self):
        reporter, out, err = self._reporter()
        reporter(progress.FileDone(
            index=1, total=1, source=Path("/x/IMG_1.CR2"),
            dest=Path("/y/out.jpg"), status="failed", error="boom",
        ))
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "failed: IMG_1.CR2: boom\n")

    def test_quiet_suppresses_everything(self):
        reporter, out, err = self._reporter(quiet=True)
        reporter(progress.FileDone(
            index=1, total=1, source=Path("/a.CR2"),
            dest=Path("/b.jpg"), status="failed", error="boom",
        ))
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "")

    def test_done_line_matches_legacy_format(self):
        reporter, out, _ = self._reporter()
        reporter(progress.Done(
            converted=2, skipped=1, failed=0, manifest=Path("/y/manifest.csv"),
        ))
        self.assertEqual(
            out.getvalue(),
            "done: 2 converted, 1 skipped, 0 failed. manifest: /y/manifest.csv\n",
        )


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run the test and verify it fails**

```bash
python3 -m unittest tests.test_progress -v   # expect: ModuleNotFoundError: raw2jpeg.progress
```

- [ ] **Step 3: Implement `raw2jpeg/progress.py`**

The exact strings above are copied from today's `runner.py` print statements. They are the contract; do not reword them.

```python
"""Progress events emitted during a run, and the console renderer for them.

`runner` describes what happened; this module decides how it is shown. That
split is what lets the GUI receive structured events without the runner
knowing a GUI exists, and without either side parsing the other's text.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, TextIO, Union


@dataclass(frozen=True)
class Scanning:
    """Discovery finished."""
    raw_count: int
    non_raw_count: int


@dataclass(frozen=True)
class MetadataRead:
    """One source's metadata has been read. `index` is 1-based."""
    index: int
    total: int
    source: Path


@dataclass(frozen=True)
class Planned:
    """Planning finished; conversion is about to start."""
    to_convert: int
    skipped: int
    collisions: int


@dataclass(frozen=True)
class FileDone:
    """One conversion finished. `status` is "converted" or "failed"."""
    index: int
    total: int
    source: Path
    dest: Path
    status: str
    error: str = ""


@dataclass(frozen=True)
class Done:
    """The run finished (or was cancelled); the manifest is written."""
    converted: int
    skipped: int
    failed: int
    manifest: Path
    cancelled: bool = False


Event = Union[Scanning, MetadataRead, Planned, FileDone, Done]
ProgressCallback = Callable[[Event], None]
ShouldCancel = Callable[[], bool]


class ConsoleReporter:
    """Renders events exactly as the CLI printed them before this existed.

    `verbose` and `quiet` mirror the existing flags. Notes that were printed
    inline by the runner (skips, mtime fallbacks) arrive as events carrying
    their own text, so this class holds no policy about which are worth
    showing beyond the verbosity flags.
    """

    def __init__(
        self,
        quiet: bool = False,
        verbose: bool = False,
        stdout: Optional[TextIO] = None,
        stderr: Optional[TextIO] = None,
    ) -> None:
        self.quiet = quiet
        self.verbose = verbose
        self._out = stdout if stdout is not None else sys.stdout
        self._err = stderr if stderr is not None else sys.stderr

    def __call__(self, event: Event) -> None:
        if self.quiet:
            return
        if isinstance(event, FileDone):
            if event.status == "converted":
                print(f"converted: {event.source.name} -> {event.dest.name}", file=self._out)
            else:
                print(f"failed: {event.source.name}: {event.error}", file=self._err)
        elif isinstance(event, Done):
            print(
                f"done: {event.converted} converted, {event.skipped} skipped, "
                f"{event.failed} failed. manifest: {event.manifest}",
                file=self._out,
            )
```

- [ ] **Step 4: Run tests and verify they pass**

```bash
python3 -m unittest tests.test_progress -v
make test
```

- [ ] **Step 5: Commit**

```bash
git add raw2jpeg/progress.py tests/test_progress.py
git commit -m "Add progress event types and console reporter"
```

---

### Task 2: Thread progress and cancellation through `runner.run()`

**Model: Opus** — this is the only task that rewires working, tested code. Two subtle traps are called out in Step 3; both are easy to miss and neither is caught by the existing suite.

**Files:**
- Modify: `raw2jpeg/runner.py`
- Modify: `tests/test_runner.py` (add cases; change nothing existing)

**Interfaces consumed:** `raw2jpeg.progress` (Task 1).

**Interfaces produced:**

```python
def run(
    src: Path, dst: Path, quality: int, jobs: int, force: bool, dry_run: bool,
    manifest_path: Optional[Path], quiet: bool, verbose: bool,
    backend: str = "auto",
    progress: Optional[progress_mod.ProgressCallback] = None,
    should_cancel: Optional[progress_mod.ShouldCancel] = None,
    only: Optional[Set[Path]] = None,
) -> int: ...
```

- `progress=None` means "construct a `ConsoleReporter` from quiet/verbose" — today's behaviour exactly.
- `should_cancel=None` means "never cancel".
- `only=None` means "convert everything discovered". When a set is given, discovery results are filtered to exactly those paths. **This is how the GUI supports picking a single file**: it passes the containing directory as `src` plus `only={chosen_file}`. Putting the filter here rather than in the GUI keeps discovery, naming and collision detection in one place — the same rule the GPU backend follows.

- [ ] **Step 1: Write failing tests** — append to `tests/test_runner.py`

```python
import csv
import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from raw2jpeg import convert as convert_mod
from raw2jpeg import metadata as metadata_mod
from raw2jpeg import progress, runner


def _fake_meta(capture_date=None):
    return metadata_mod.ImageMetadata(
        capture_date=capture_date, width=100, height=50, orientation=1,
    )


class ProgressCallbackTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        root = Path(self._tmp.name)
        self.src = root / "src"
        self.dst = root / "dst"
        self.src.mkdir()
        for name in ("IMG_0001.CR2", "IMG_0002.CR2"):
            (self.src / name).write_bytes(b"raw")
        self.addCleanup(self._tmp.cleanup)

    def _run(self, events=None, should_cancel=None, only=None, progress_cb=...):
        if progress_cb is ...:
            progress_cb = (events.append if events is not None else None)
        with mock.patch.object(metadata_mod, "get_metadata", return_value=_fake_meta()), \
             mock.patch.object(
                 convert_mod, "convert_one",
                 return_value=convert_mod.ConvertOutcome(status="converted", dest_bytes=10),
             ):
            return runner.run(
                src=self.src, dst=self.dst, quality=85, jobs=2, backend="sips",
                force=False, dry_run=False, manifest_path=None,
                quiet=True, verbose=False,
                progress=progress_cb, should_cancel=should_cancel, only=only,
            )

    def test_done_event_is_last_and_counts_conversions(self):
        events = []
        self._run(events)
        self.assertIsInstance(events[-1], progress.Done)
        self.assertEqual(events[-1].converted, 2)
        self.assertFalse(events[-1].cancelled)

    def test_emits_one_file_done_per_conversion(self):
        events = []
        self._run(events)
        done = [e for e in events if isinstance(e, progress.FileDone)]
        self.assertEqual(len(done), 2)
        self.assertEqual({e.total for e in done}, {2})

    def test_only_filter_restricts_to_one_file(self):
        events = []
        self._run(events, only={self.src / "IMG_0001.CR2"})
        done = [e for e in events if isinstance(e, progress.FileDone)]
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0].source.name, "IMG_0001.CR2")

    def test_progress_none_still_prints_to_stdout(self):
        """The CLI path must be untouched when no callback is supplied."""
        buf = io.StringIO()
        with redirect_stdout(buf):
            with mock.patch.object(metadata_mod, "get_metadata", return_value=_fake_meta()), \
                 mock.patch.object(
                     convert_mod, "convert_one",
                     return_value=convert_mod.ConvertOutcome(status="converted", dest_bytes=10),
                 ):
                runner.run(
                    src=self.src, dst=self.dst, quality=85, jobs=2, backend="sips",
                    force=False, dry_run=False, manifest_path=None,
                    quiet=False, verbose=False,
                )
        self.assertIn("done: 2 converted", buf.getvalue())

    def test_cancellation_stops_early_and_still_writes_manifest(self):
        events = []
        self._run(events, should_cancel=lambda: True)
        self.assertTrue(events[-1].cancelled)
        manifest = self.dst / "manifest.csv"
        self.assertTrue(manifest.exists())
        with manifest.open() as fh:
            self.assertGreaterEqual(len(list(csv.DictReader(fh))), 1)
```

- [ ] **Step 2: Run and verify they fail**

```bash
python3 -m unittest tests.test_runner -v
```

- [ ] **Step 3: Implement in `raw2jpeg/runner.py`**

Add the two parameters, and at the top of `run()`:

```python
report = progress if progress is not None else progress_mod.ConsoleReporter(
    quiet=quiet, verbose=verbose
)
cancelled = False
```

Replace each existing `print(...)` of a conversion result with a `report(...)` call. `_record()` becomes:

```python
def _record(item: PlanItem, outcome: convert_mod.ConvertOutcome, index: int, total: int) -> None:
    src_bytes = _safe_size(item.source)
    rows.append(ManifestRow(...))          # unchanged
    report(progress_mod.FileDone(
        index=index, total=total, source=item.source, dest=item.dest,
        status=outcome.status, error=outcome.error,
    ))
```

Emit `Scanning` after `discover()`, `MetadataRead` inside the metadata loop, `Planned` before conversion, and `Done` after `write_manifest()`.

**Trap 1 — manifest row ordering.** Today the sips path uses `pool.map`, which yields results in *input* order. Cancellation requires `as_completed`, which does not. Collect rows into an index-keyed dict and flatten in input order before writing, so manifests stay deterministic:

```python
with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
    futures = {pool.submit(_do, item): i for i, item in enumerate(to_convert)}
    completed = 0
    for fut in concurrent.futures.as_completed(futures):
        item, outcome = fut.result()
        completed += 1
        _record(item, outcome, completed, len(to_convert))
        if should_cancel is not None and should_cancel():
            cancelled = True
            for pending in futures:
                pending.cancel()
            break
```

**Trap 2 — the manifest must still be written after a cancel.** The `write_manifest()` call must not sit behind an early `return`. A cancelled run reports what it completed; that is the whole point of cancelling between files.

Pass `cancelled=cancelled` into the final `Done` event.

- [ ] **Step 4: Run the full suite**

```bash
make test   # every pre-existing test must pass untouched
```

- [ ] **Step 5: Verify the CLI is byte-identical**

```bash
./bin/raw2jpeg samples out --dry-run
./bin/raw2jpeg samples /tmp/gui-check --backend sips
# Compare against `git stash`-ed output if in any doubt.
```

- [ ] **Step 6: Commit**

```bash
git add raw2jpeg/runner.py tests/test_runner.py
git commit -m "Thread progress events and cancellation through runner.run()"
```

---

### Task 3: Stream GPU helper output and support cancellation

**Model: Opus** — subprocess streaming, out-of-order concurrent output, and temp-file cleanup after a kill. The failure mode is orphaned `.partial` files in a user's photo folder, which is worse than a visible bug.

**Files:**
- Modify: `raw2jpeg/gpu.py`
- Test: `tests/test_gpu_streaming.py`

**Interfaces produced:**

```python
def convert_batch(
    jobs, quality, source_meta, helper=None,
    on_result: Optional[Callable[[Path, convert_mod.ConvertOutcome], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> Dict[Path, convert_mod.ConvertOutcome]: ...
```

**Context the implementer needs:** the Swift helper already writes one line per completed file via an unbuffered `FileHandle.standardOutput.write()` under an `NSLock`. **No Swift change is required.** Lines arrive in completion order, not input order, because the helper uses `DispatchQueue.concurrentPerform`. Its temp files are named `.<stem>.<pid>.<idx>.partial` in the destination directory.

- [ ] **Step 1: Write failing test** — `tests/test_gpu_streaming.py`

Use a fake helper script so the test needs no GPU and no Metal device. The
helper reads job lines from stdin — `source\tdest\twidth\theight\tneeds_date` —
and echoes `OK\t<dest>\t<bytes>`, which is the whole contract `gpu.py` depends on.

```python
import os
import time
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from raw2jpeg import gpu
from raw2jpeg import metadata as metadata_mod

# Pauses between results so "did the callback fire early?" is measurable
# rather than a race. Reads stdin, so it exercises the real wire format.
SLOW_HELPER = r"""#!/bin/sh
first=1
while IFS='	' read -r src dst w h nd; do
    [ "$first" = 1 ] || sleep 0.3
    first=0
    printf 'OK\t%s\t1234\n' "$dst"
done
"""

# Emits one result, then hangs. Cancellation must kill it rather than wait.
HANGING_HELPER = r"""#!/bin/sh
read -r line
dst=$(printf '%s' "$line" | cut -f2)
printf 'OK\t%s\t1234\n' "$dst"
sleep 30
"""


def write_helper(directory: Path, body: str) -> Path:
    path = directory / "fake-helper"
    path.write_text(body)
    path.chmod(0o755)
    return path


def make_jobs(tmp: Path, count: int):
    """Returns (jobs, source_meta) shaped exactly as runner passes them."""
    jobs, source_meta = [], {}
    for i in range(count):
        source = tmp / f"IMG_{i}.CR2"
        source.write_bytes(b"not really raw")
        jobs.append((source, tmp / f"2025-01-01_IMG_{i}.jpg"))
        source_meta[source] = metadata_mod.ImageMetadata(
            capture_date=datetime(2025, 1, 1), width=6000, height=4000, orientation=1
        )
    return jobs, source_meta


class StreamingTests(unittest.TestCase):
    def test_on_result_fires_before_the_process_exits(self):
        """Results must arrive per line. This fails today: subprocess.run()
        returns only when the whole batch is done, so both callbacks would
        land at the end and the GUI would sit silent for the entire run."""
        with TemporaryDirectory() as td:
            tmp = Path(td)
            helper = write_helper(tmp, SLOW_HELPER)
            jobs, source_meta = make_jobs(tmp, 2)

            fired = []
            start = time.monotonic()
            gpu.convert_batch(
                jobs, 85, source_meta, helper=helper,
                on_result=lambda src, outcome: fired.append(time.monotonic() - start),
            )
            elapsed = time.monotonic() - start

            self.assertEqual(len(fired), 2)
            # The first result predates the second by roughly the helper's sleep.
            self.assertLess(fired[0], elapsed - 0.2)

    def test_results_are_unchanged_when_no_callback_is_given(self):
        """Every existing caller passes no callback and must be unaffected."""
        with TemporaryDirectory() as td:
            tmp = Path(td)
            helper = write_helper(tmp, SLOW_HELPER)
            jobs, source_meta = make_jobs(tmp, 2)

            outcomes = gpu.convert_batch(jobs, 85, source_meta, helper=helper)

            self.assertEqual(len(outcomes), 2)
            for source, _ in jobs:
                self.assertEqual(outcomes[source].status, "converted")
                self.assertEqual(outcomes[source].dest_bytes, 1234)

    def test_cancellation_kills_the_helper_and_omits_unattempted_files(self):
        with TemporaryDirectory() as td:
            tmp = Path(td)
            helper = write_helper(tmp, HANGING_HELPER)
            jobs, source_meta = make_jobs(tmp, 3)

            seen = []

            def cancel_after_first() -> bool:
                return bool(seen)

            start = time.monotonic()
            outcomes = gpu.convert_batch(
                jobs, 85, source_meta, helper=helper,
                on_result=lambda src, outcome: seen.append(src),
                should_cancel=cancel_after_first,
            )

            # Returns promptly rather than waiting out the helper's sleep 30.
            self.assertLess(time.monotonic() - start, 10)
            self.assertEqual(outcomes[jobs[0][0]].status, "converted")
            # The rest were never attempted. Recording them as failures would
            # put 190 bogus FAIL rows in the manifest of a cancelled run.
            for source, _ in jobs[1:]:
                self.assertNotIn(source, outcomes)

    def test_cancellation_removes_orphaned_partial_files(self):
        """A killed helper leaves .<stem>.<pid>.<idx>.partial behind. Those
        must not be left sitting in the user's photo folder."""
        with TemporaryDirectory() as td:
            tmp = Path(td)
            dest_dir = tmp / "out"
            dest_dir.mkdir()
            helper = write_helper(tmp, HANGING_HELPER)
            jobs, source_meta = make_jobs(tmp, 2)
            jobs = [(source, dest_dir / dest.name) for source, dest in jobs]

            seen = []
            orphan_holder = {}

            def cancel_after_first() -> bool:
                if seen and "made" not in orphan_holder:
                    # Stand in for a partial the helper was mid-write on.
                    orphan = dest_dir / f".IMG_1.{gpu.last_helper_pid()}.1.partial"
                    orphan.write_bytes(b"half a jpeg")
                    orphan_holder["made"] = orphan
                return bool(seen)

            gpu.convert_batch(
                jobs, 85, source_meta, helper=helper,
                on_result=lambda src, outcome: seen.append(src),
                should_cancel=cancel_after_first,
            )

            self.assertFalse(orphan_holder["made"].exists())
            self.assertEqual(list(dest_dir.glob("*.partial")), [])
```

`gpu.last_helper_pid()` is a small module-level accessor returning the PID of
the most recently spawned helper, added in Step 3 so the cleanup glob and this
test agree on the pattern instead of guessing at it.

- [ ] **Step 2: Run and verify it fails**

```bash
python3 -m unittest tests.test_gpu_streaming -v
```

- [ ] **Step 3: Replace `subprocess.run` with streaming `Popen`**

```python
proc = subprocess.Popen(
    [str(binary), "--quality", str(quality)],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    text=True,
)
global _LAST_HELPER_PID
_LAST_HELPER_PID = proc.pid
proc.stdin.write("\n".join(lines) + "\n")
proc.stdin.close()

cancelled = False
for line in proc.stdout:                    # iterates as lines arrive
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
stderr_text = proc.stderr.read()
```

Extract the existing `OK`/`FAIL` parsing into `_parse_result_line()` unchanged — the wire format is not being altered, only when it is read.

Add the module-level PID accessor next to `HELPER_NAME`, so the cleanup glob below and the test agree on one source of truth for the temp-file pattern:

```python
_LAST_HELPER_PID: Optional[int] = None


def last_helper_pid() -> Optional[int]:
    """PID of the most recently spawned helper. Used to find its temp files."""
    return _LAST_HELPER_PID
```

**After a cancel, clean up the helper's orphaned temp files.** `proc.pid` identifies them:

```python
if cancelled:
    for _, dest in jobs:
        for leftover in dest.parent.glob(f".*.{proc.pid}.*.partial"):
            try:
                leftover.unlink()
            except OSError:
                pass
```

Keep the existing `outcomes.setdefault(...)` sweep for unreported files, but do not apply it after a deliberate cancel — those files were never attempted and should not be recorded as failures.

- [ ] **Step 4: Run tests**

```bash
python3 -m unittest tests.test_gpu_streaming -v
make test
```

- [ ] **Step 5: Verify against the real helper**

```bash
make build
./bin/raw2jpeg samples /tmp/gui-gpu --backend gpu --force
ls -a /tmp/gui-gpu | grep partial && echo "LEAK" || echo "clean"
```

- [ ] **Step 6: Commit**

```bash
git add raw2jpeg/gpu.py tests/test_gpu_streaming.py
git commit -m "Stream GPU helper results incrementally and support cancellation"
```

---

### Task 4: GUI worker thread

**Model: Opus** — Qt threading. Emitting a signal is the only safe way out of the worker; a direct widget call from here is a crash that may not reproduce on demand.

**Files:**
- Create: `raw2jpeg/gui/__init__.py`, `raw2jpeg/gui/worker.py`

**Interfaces consumed:** `runner.run(..., progress=, should_cancel=)` (Task 2), `raw2jpeg.progress` events (Task 1).

**Interfaces produced:**

```python
class ConversionWorker(QThread):
    event = Signal(object)      # carries a progress.Event
    finished_with_code = Signal(int)

    def __init__(
        self, *, src: Path, dst: Path, quality: int,
        only: Optional[Set[Path]] = None, parent=None,
    ) -> None: ...
    def cancel(self) -> None: ...
```

- [ ] **Step 1: Implement `raw2jpeg/gui/worker.py`**

```python
"""Runs a conversion off the UI thread.

The worker owns no widgets and imports nothing from `window`. Everything it
has to say leaves through `event`; Qt marshals that into the main thread,
which is the only place widgets may be touched.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional, Set

from PySide6.QtCore import QThread, Signal

from .. import runner


class ConversionWorker(QThread):
    event = Signal(object)
    finished_with_code = Signal(int)

    def __init__(
        self, *, src: Path, dst: Path, quality: int,
        only: Optional[Set[Path]] = None, parent=None,
    ) -> None:
        super().__init__(parent)
        self._src = src
        self._dst = dst
        self._quality = quality
        self._only = only
        self._cancelled = False

    def cancel(self) -> None:
        """Safe to call from the UI thread: a bool write, checked between files."""
        self._cancelled = True

    def run(self) -> None:
        try:
            code = runner.run(
                src=self._src,
                dst=self._dst,
                quality=self._quality,
                jobs=os.cpu_count() or 1,
                backend="auto",
                force=False,
                dry_run=False,
                manifest_path=None,
                quiet=True,          # console output is meaningless in a GUI
                verbose=False,
                progress=self.event.emit,
                should_cancel=lambda: self._cancelled,
                only=self._only,
            )
        except Exception as exc:                      # noqa: BLE001
            # A crash here would otherwise kill the thread silently and leave
            # the window stuck on "Converting…" forever.
            from .. import progress as progress_mod
            self.event.emit(progress_mod.Done(
                converted=0, skipped=0, failed=0,
                manifest=self._dst / "manifest.csv", cancelled=True,
            ))
            self.finished_with_code.emit(1)
            return
        self.finished_with_code.emit(code)
```

**A single source file is a valid input.** `runner.run()` takes a directory, so when the user picks one file the window passes its parent directory as `src` and `{that_file}` as `only` (Task 5). Filtering stays in the runner rather than the GUI, so discovery, naming and collision detection keep living in one place.

- [ ] **Step 2: Verify it imports**

```bash
uv run --with PySide6 python -c "from raw2jpeg.gui.worker import ConversionWorker; print('ok')"
```

- [ ] **Step 3: Commit**

```bash
git add raw2jpeg/gui/__init__.py raw2jpeg/gui/worker.py
git commit -m "Add GUI conversion worker thread"
```

---

### Task 5: The window

**Model: Sonnet** — standard PySide6 widget work with a clear contract on both sides.

**Files:**
- Create: `raw2jpeg/gui/window.py`

**Interfaces consumed:** `ConversionWorker` (Task 4), `raw2jpeg.progress` events (Task 1).

**Interfaces produced:** `MainWindow` (imported by Task 6's entry point).

- [ ] **Step 1: Implement `raw2jpeg/gui/window.py`**

```python
"""The single application window.

Holds no conversion logic. It collects three inputs, hands them to a
ConversionWorker, and renders the events that come back.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional, Set

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
    QProgressBar, QPushButton, QSlider, QVBoxLayout, QWidget,
)

from .. import progress as progress_mod
from .worker import ConversionWorker


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("raw2jpeg")
        self.setMinimumWidth(560)

        self._source: Optional[Path] = None      # a file or a directory
        self._output: Optional[Path] = None
        self._worker: Optional[ConversionWorker] = None

        self.source_field = QLineEdit(readOnly=True, placeholderText="No source chosen")
        pick_file = QPushButton("Choose File…")
        pick_folder = QPushButton("Choose Folder…")
        pick_file.clicked.connect(self._choose_file)
        pick_folder.clicked.connect(self._choose_folder)

        self.output_field = QLineEdit(readOnly=True, placeholderText="No output folder chosen")
        pick_output = QPushButton("Choose…")
        pick_output.clicked.connect(self._choose_output)

        self.quality = QSlider(Qt.Horizontal, minimum=1, maximum=100, value=85)
        self.quality_label = QLabel("85")
        self.quality.valueChanged.connect(lambda v: self.quality_label.setText(str(v)))

        self.bar = QProgressBar(textVisible=True)
        self.bar.setRange(0, 1)
        self.status = QLabel("")
        self.status.setWordWrap(True)

        self.action = QPushButton("Convert")
        self.action.setEnabled(False)
        self.action.clicked.connect(self._on_action)
        self.reveal = QPushButton("Show in Finder")
        self.reveal.setVisible(False)
        self.reveal.clicked.connect(self._reveal_output)

        layout = QVBoxLayout()
        for label, field, *buttons in (
            ("Source", self.source_field, pick_file, pick_folder),
            ("Output folder", self.output_field, pick_output),
        ):
            layout.addWidget(QLabel(label))
            row = QHBoxLayout()
            row.addWidget(field)
            for button in buttons:
                row.addWidget(button)
            layout.addLayout(row)

        quality_row = QHBoxLayout()
        quality_row.addWidget(QLabel("Quality"))
        quality_row.addWidget(self.quality)
        quality_row.addWidget(self.quality_label)
        layout.addLayout(quality_row)

        layout.addWidget(self.bar)
        layout.addWidget(self.status)
        buttons_row = QHBoxLayout()
        buttons_row.addStretch()
        buttons_row.addWidget(self.reveal)
        buttons_row.addWidget(self.action)
        layout.addLayout(buttons_row)

        container = QWidget()
        container.setLayout(layout)
        self.setCentralWidget(container)

    # ---- input -----------------------------------------------------------

    def _choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose a RAW file")
        if path:
            self._set_source(Path(path))

    def _choose_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose a folder of RAW files")
        if path:
            self._set_source(Path(path))

    def _choose_output(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose an output folder")
        if path:
            self._output = Path(path)
            self.output_field.setText(path)
            self._refresh_action()

    def _set_source(self, path: Path) -> None:
        self._source = path
        self.source_field.setText(str(path))
        self._refresh_action()

    def _refresh_action(self) -> None:
        self.action.setEnabled(self._source is not None and self._output is not None)

    # ---- running ---------------------------------------------------------

    def _on_action(self) -> None:
        if self._worker is not None:
            self.action.setEnabled(False)      # cannot be pressed twice
            self.status.setText("Cancelling after the current file…")
            self._worker.cancel()
            return
        self._start()

    def _start(self) -> None:
        assert self._source is not None and self._output is not None
        # A chosen file is converted by scanning its parent and filtering to
        # it, so discovery/naming/collision logic stays in the runner.
        if self._source.is_dir():
            src, only = self._source, None
        else:
            src, only = self._source.parent, {self._source}

        self.reveal.setVisible(False)
        self.bar.setRange(0, 0)                # indeterminate while scanning
        self.status.setText("Scanning…")
        self.action.setText("Cancel")

        self._worker = ConversionWorker(
            src=src, dst=self._output, quality=self.quality.value(), only=only, parent=self,
        )
        self._worker.event.connect(self._on_event)
        self._worker.finished_with_code.connect(self._on_finished)
        self._worker.start()

    def _on_event(self, event: progress_mod.Event) -> None:
        if isinstance(event, progress_mod.Scanning):
            self.status.setText(f"Found {event.raw_count} RAW files. Reading metadata…")
        elif isinstance(event, progress_mod.MetadataRead):
            # Metadata is a large share of a GPU-backed run; without this the
            # bar would sit still through the first half of the work.
            self.status.setText(f"Reading metadata {event.index} of {event.total}…")
        elif isinstance(event, progress_mod.Planned):
            self.bar.setRange(0, max(1, event.to_convert))
            self.bar.setValue(0)
            self.status.setText(f"Converting {event.to_convert} files…")
        elif isinstance(event, progress_mod.FileDone):
            self.bar.setValue(event.index)
            self.status.setText(
                f"{event.source.name} → {event.dest.name}"
                if event.status == "converted"
                else f"Failed: {event.source.name}: {event.error}"
            )
        elif isinstance(event, progress_mod.Done):
            self.bar.setRange(0, 1)
            self.bar.setValue(1)
            prefix = "Cancelled — " if event.cancelled else ""
            self.status.setText(
                f"{prefix}{event.converted} converted, "
                f"{event.skipped} skipped, {event.failed} failed."
            )
            self.reveal.setVisible(True)

    def _on_finished(self, _code: int) -> None:
        self._worker = None
        self.action.setText("Convert")
        self._refresh_action()

    def _reveal_output(self) -> None:
        if self._output is not None:
            subprocess.run(["/usr/bin/open", str(self._output)], check=False)

    # ---- shutdown --------------------------------------------------------

    def closeEvent(self, event) -> None:
        """A QThread destroyed while running is a hard crash, not an exception."""
        if self._worker is not None:
            self._worker.cancel()
            self._worker.wait()
        super().closeEvent(event)
```

- [ ] **Step 2: Run it and click through**

```bash
uv run --with PySide6 python -m raw2jpeg.gui
```

Check by hand: convert a folder, watch the bar move during *both* phases, cancel mid-run, confirm no `.partial` files remain and the manifest exists.

- [ ] **Step 3: Commit**

```bash
git add raw2jpeg/gui/window.py
git commit -m "Add GUI main window"
```

---

### Task 6: Entry point and `make gui`

**Model: Haiku** — mechanical.

**Files:**
- Create: `raw2jpeg/gui/__main__.py`
- Modify: `Makefile`

- [ ] **Step 1: Create `raw2jpeg/gui/__main__.py`**

```python
"""Entry point: `python -m raw2jpeg.gui`."""

import sys

from PySide6.QtWidgets import QApplication

from .window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("raw2jpeg")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 2: Add the `gui` target to `Makefile`**

Follow the existing `## ` comment convention so `make help` picks it up:

```makefile
.PHONY: gui
gui: ## Run the GUI from source (development; requires uv)
	@command -v uv >/dev/null 2>&1 || { echo "uv not found: https://docs.astral.sh/uv/"; exit 1; }
	@uv run --with PySide6 python -m raw2jpeg.gui
```

- [ ] **Step 3: Verify**

```bash
make help | grep gui
make gui
```

- [ ] **Step 4: Commit**

```bash
git add raw2jpeg/gui/__main__.py Makefile
git commit -m "Add GUI entry point and make gui target"
```

---

### Task 7: Icon, app bundle, and the quarantine check

**Model: Haiku** — plist, shell, and one documented verification with a yes/no answer.

**This task gates Task 8.** If Step 5 shows the bundle *is* quarantined, stop and report: the distribution design in the spec depends on it not being, and Tasks 8–10 need redesign before they are worth starting.

**Files:**
- Create: `packaging/Info.plist`, `packaging/launcher.sh`
- Modify: `Makefile`, `.gitignore`
- Commit: `icon.png` (already present at repo root, 1024×1024, currently untracked)

- [ ] **Step 1: Commit the icon source**

```bash
git add icon.png
git commit -m "Add application icon source"
```

- [ ] **Step 2: Create `packaging/Info.plist`**

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>              <string>raw2jpeg</string>
  <key>CFBundleDisplayName</key>       <string>raw2jpeg</string>
  <key>CFBundleIdentifier</key>        <string>com.jeancsil.raw2jpeg</string>
  <key>CFBundleVersion</key>           <string>1.0.0</string>
  <key>CFBundleShortVersionString</key><string>1.0.0</string>
  <key>CFBundleExecutable</key>        <string>raw2jpeg</string>
  <key>CFBundleIconFile</key>          <string>icon</string>
  <key>CFBundlePackageType</key>       <string>APPL</string>
  <key>NSHighResolutionCapable</key>   <true/>
  <key>LSMinimumSystemVersion</key>    <string>13.0</string>
</dict>
</plist>
```

- [ ] **Step 3: Create `packaging/launcher.sh`**

`@PYTHON@` is substituted at build time — by `uv` locally, by the formula's venv when installed.

```sh
#!/bin/sh
# Contents/MacOS/raw2jpeg — the bundle's executable.
# Finder launches this with no useful working directory, so everything is
# resolved from the bundle's own location.
exec "@PYTHON@" -m raw2jpeg.gui "$@"
```

- [ ] **Step 4: Add `icon` and `app` targets to `Makefile`**

`sips` and `iconutil` both ship with macOS, so the `.icns` is generated rather than committed. Only these ten names are valid in an iconset; `iconutil` rejects others.

```makefile
APP       := build/raw2jpeg.app
ICONSET   := build/icon.iconset

.PHONY: icon
icon: ## Generate icon.icns from icon.png
	@rm -rf $(ICONSET) && mkdir -p $(ICONSET)
	@for s in 16 32 128 256 512; do \
		sips -z $$s $$s icon.png --out $(ICONSET)/icon_$${s}x$${s}.png >/dev/null; \
		sips -z $$((s*2)) $$((s*2)) icon.png \
			--out $(ICONSET)/icon_$${s}x$${s}@2x.png >/dev/null; \
	done
	@iconutil -c icns $(ICONSET) -o build/icon.icns
	@echo "Built build/icon.icns"

.PHONY: app
app: icon ## Assemble raw2jpeg.app (unsigned; built locally so it is not quarantined)
	@rm -rf $(APP)
	@mkdir -p $(APP)/Contents/MacOS $(APP)/Contents/Resources
	@cp packaging/Info.plist $(APP)/Contents/Info.plist
	@cp build/icon.icns $(APP)/Contents/Resources/icon.icns
	@sed 's|@PYTHON@|$(GUI_PYTHON)|g' packaging/launcher.sh \
		> $(APP)/Contents/MacOS/raw2jpeg
	@chmod +x $(APP)/Contents/MacOS/raw2jpeg
	@echo "Built $(APP)"
```

Add `GUI_PYTHON ?= python3` near the other variables at the top of the Makefile, and `build/` to `.gitignore`.

- [ ] **Step 5: Verify the quarantine assumption — THE GATE**

```bash
make app
xattr -p com.apple.quarantine build/raw2jpeg.app 2>&1
# Expected: "No such xattr" — that is a PASS.
# If it prints a quarantine value, STOP and report before continuing.
open build/raw2jpeg.app
# Expected: the window opens with no Gatekeeper dialog.
```

- [ ] **Step 6: Commit**

```bash
git add packaging/ Makefile .gitignore
git commit -m "Add app bundle assembly with generated icon"
```

---

### Task 8: Homebrew formula and tap

**Model: Sonnet** — needs judgment on venv/resource generation and research into formula conventions.

**Files:**
- Create: `packaging/raw2jpeg.rb`

**Depends on Task 7's gate having passed.**

- [ ] **Step 1: Draft `packaging/raw2jpeg.rb` without resource stanzas**

Resource stanzas are generated *from* a formula, so the draft comes first. Write everything except the `resource` blocks.

Key requirements, each with a reason:

```ruby
# - depends_on "python@3.13"  (NOT system python: PySide6 needs >=3.10, macOS ships 3.9.6)
# - depends_on :macos
# - Use virtualenv_install_with_resources for PySide6.
# - In `install`, run swiftc to build bin/raw2jpeg-gpu. Homebrew requires
#   Command Line Tools, so swiftc is guaranteed present — every Homebrew user
#   gets the fast backend rather than it being an optional local build.
# - Assemble raw2jpeg.app inside the prefix with @PYTHON@ pointing at
#   libexec/"bin/python", then tell the user to copy it in `caveats`.
#   Formulae must not write outside their prefix, so the copy is the
#   user's action.
# - `test do` should run the CLI's --dry-run against a temp dir.
```

- [ ] **Step 2: Generate the PySide6 resource stanzas**

`virtualenv_install_with_resources` needs a `resource` block per PyPI dependency, with URL and sha256. Homebrew generates these; do not hand-write them.

```bash
brew update-python-resources packaging/raw2jpeg.rb
```

If it cannot resolve the formula outside a tap, copy the draft to the tap created in Step 3 and run it there against `Formula/raw2jpeg.rb`, then copy the result back.

- [ ] **Step 3: Create the tap and install from it**

```bash
# Tap repo must be named homebrew-tap for `brew tap jeancsil/tap` to resolve.
gh repo create jeancsil/homebrew-tap --public
# Copy packaging/raw2jpeg.rb to Formula/raw2jpeg.rb in that repo, then:
brew tap jeancsil/tap
brew install --build-from-source jeancsil/tap/raw2jpeg
```

- [ ] **Step 4: Verify end to end on a clean path**

```bash
raw2jpeg --help
xattr -p com.apple.quarantine "$(brew --prefix)/opt/raw2jpeg/raw2jpeg.app" 2>&1  # expect: No such xattr
open "$(brew --prefix)/opt/raw2jpeg/raw2jpeg.app"
```

- [ ] **Step 5: Commit**

```bash
git add packaging/raw2jpeg.rb
git commit -m "Add Homebrew formula"
```

---

### Task 9: CI

**Model: Sonnet** — small, but runner details matter and failures are slow to diagnose.

**Files:**
- Create: `.github/workflows/ci.yml`

- [ ] **Step 1: Write the workflow**

There are no release artifacts — the formula builds on the user's machine, so CI proves the build works rather than producing a download.

```yaml
name: CI
on: [push, pull_request]

jobs:
  test:
    runs-on: macos-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"   # PySide6 needs >=3.10; runners' default may be older
      - run: make deps
      - run: make test
      - run: make build            # compile the Swift GPU helper
      - run: make app              # prove the bundle assembles
      - name: Verify bundle is not quarantined
        run: |
          if xattr -p com.apple.quarantine build/raw2jpeg.app 2>/dev/null; then
            echo "::error::bundle is quarantined; distribution assumption broken"
            exit 1
          fi
```

Note: `make build` needs a Metal device for `is_available()` to return true, which GitHub runners may lack. CI verifies the helper *compiles*; it must not assert the GPU backend is selectable.

- [ ] **Step 2: Push and confirm green**

```bash
git add .github/workflows/ci.yml
git commit -m "Add CI workflow"
git push
gh run watch
```

---

### Task 10: Documentation

**Model: Haiku** — mechanical once everything above has settled.

**Files:**
- Modify: `README.md`

- [ ] **Step 1: Update `README.md`**

Required content:
- An **Install** section leading with `brew install jeancsil/tap/raw2jpeg`, then "drag raw2jpeg.app to Applications".
- A **GUI** section with what the window does and `make gui` for development.
- **Amend the dependency claim.** The current opening says "Standard library only — no Pillow, no rawpy, no pip installs." That stays true for the CLI and is false for the GUI. Say so explicitly rather than deleting the claim — it is a real property of the CLI and worth keeping, but it must be scoped.
- A line stating the app is unsigned, that Homebrew builds it locally, and that this is why no Gatekeeper warning appears.

- [ ] **Step 2: Commit**

```bash
git add README.md
git commit -m "Document GUI installation and usage"
```

---

## Task dependency order

```
Task 1 (progress types)
  ├─→ Task 2 (runner)  ─→ Task 4 (worker) ─→ Task 5 (window) ─→ Task 6 (entry point)
  └─→ Task 3 (gpu streaming) ─┘                                        │
                                                                       ↓
                                              Task 7 (bundle + GATE) ─→ Task 8 (formula) ─→ Task 9 (CI) ─→ Task 10 (docs)
```

Tasks 2 and 3 are independent of each other and can run in parallel after Task 1.
