import contextlib
import os
import signal
import sys
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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

# Reports every job in one burst, then hangs. Models the real helper, which
# converts concurrently and so has usually reported several more files than
# the caller has read by the time it is killed.
BURST_HELPER = r"""#!/bin/sh
tmpf=$(mktemp); outf=$(mktemp)
cat > "$tmpf"
while IFS='	' read -r src dst w h nd; do
    [ -n "$dst" ] && printf 'OK\t%s\t1234\n' "$dst" >> "$outf"
done < "$tmpf"
# One write, so every result is in the pipe before the caller reads any of
# them. Emitting them one at a time would race with the kill.
cat "$outf"
rm -f "$tmpf" "$outf"
sleep 30
"""


# Floods stderr before emitting a single result. A pipe holds 16-64 KB on
# macOS and the driver only reads stderr after the stdout loop ends, so with
# stderr=PIPE the helper blocks here forever: nothing reaches stdout, the
# caller's read loop never sees EOF, and the run hangs with no way to cancel.
# Models framework noise (CoreImage/Metal warnings), not the helper's own
# writes, which only happen during argument parsing.
NOISY_STDERR_HELPER = r"""#!/bin/sh
yes 'CoreImage: warning: this is the kind of per-image framework noise that lands on stderr' \
    | head -n 4000 >&2
while IFS='	' read -r src dst w h nd; do
    printf 'OK\t%s\t1234\n' "$dst"
done
"""

# Takes its jobs, reports nothing, and dies with a reason on stderr.
CRASHING_HELPER = r"""#!/bin/sh
cat > /dev/null
echo 'helper crashed: no Metal device' >&2
exit 3
"""

# Ignores SIGTERM, so terminate() alone never reaps it. Cancellation has to
# escalate to SIGKILL rather than block on wait() until the sleep expires.
SIGTERM_PROOF_HELPER = r"""#!/bin/sh
trap '' TERM
read -r line
dst=$(printf '%s' "$line" | cut -f2)
printf 'OK\t%s\t1234\n' "$dst"
sleep 10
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

    def test_cancellation_keeps_results_the_helper_had_already_emitted(self):
        """Found against the real helper: cancelling a 200-file batch left
        four JPEGs on disk but only one manifest row. The helper converts
        concurrently and had reported them already; those lines were still
        sitting unread in the pipe when it was killed. A result only exists
        after its file has been renamed into place, so dropping one means a
        converted file the manifest never mentions."""
        with TemporaryDirectory() as td:
            tmp = Path(td)
            helper = write_helper(tmp, BURST_HELPER)
            jobs, source_meta = make_jobs(tmp, 5)

            seen = []
            start = time.monotonic()
            outcomes = gpu.convert_batch(
                jobs, 85, source_meta, helper=helper,
                on_result=lambda src, outcome: seen.append(src),
                should_cancel=lambda: bool(seen),
            )

            self.assertLess(time.monotonic() - start, 10)
            # Cancellation happened after the first result, but all five had
            # been emitted and must survive it.
            for source, _ in jobs:
                self.assertIn(source, outcomes)
                self.assertEqual(outcomes[source].status, "converted")
            # The recovered ones are reported too, so a caller recording via
            # on_result alone still accounts for every one of them.
            self.assertEqual(len(seen), len(jobs))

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

    def test_a_helper_that_floods_stderr_does_not_deadlock(self):
        """stderr must not be a pipe. run() drained both pipes concurrently
        via communicate(); a streaming stdout loop cannot, so a full stderr
        pipe blocks the helper, which stops writing stdout, so the loop never
        sees EOF. That hang is unkillable from the GUI: no result ever
        arrives, so should_cancel is never even polled."""
        with TemporaryDirectory() as td:
            tmp = Path(td)
            helper = write_helper(tmp, NOISY_STDERR_HELPER)
            jobs, source_meta = make_jobs(tmp, 2)

            box = {}

            def run():
                box["outcomes"] = gpu.convert_batch(jobs, 85, source_meta, helper=helper)

            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            worker.join(30)

            if worker.is_alive():
                # Free the wedged helper so the rest of the suite can run.
                pid = gpu.last_helper_pid()
                if pid is not None:
                    with contextlib.suppress(OSError):
                        os.kill(pid, signal.SIGKILL)
                worker.join(10)
                self.fail("convert_batch deadlocked on a helper that filled its stderr pipe")

            # Not just "did not hang": every result still has to come through.
            for source, _ in jobs:
                self.assertEqual(box["outcomes"][source].status, "converted")

    def test_stderr_still_explains_a_crash_now_that_it_is_a_temp_file(self):
        """Moving stderr off a pipe must not cost the failure reason. The
        only other coverage of this path mocks Popen, so it would not notice
        the driver reading from the wrong place."""
        with TemporaryDirectory() as td:
            tmp = Path(td)
            helper = write_helper(tmp, CRASHING_HELPER)
            jobs, source_meta = make_jobs(tmp, 2)

            outcomes = gpu.convert_batch(jobs, 85, source_meta, helper=helper)

            # Silence from the helper is a failure, never a success: the
            # originals may be deleted on the strength of this answer.
            for source, _ in jobs:
                self.assertEqual(outcomes[source].status, "failed")
                self.assertIn("no Metal device", outcomes[source].error)
                self.assertIn("exited 3", outcomes[source].error)

    def test_cancelling_a_helper_that_ignores_sigterm_still_returns(self):
        """terminate() is a request, not a guarantee. A bare wait() after it
        blocks for as long as the helper cares to live, which from the GUI is
        a Cancel button that never comes back."""
        with TemporaryDirectory() as td:
            tmp = Path(td)
            helper = write_helper(tmp, SIGTERM_PROOF_HELPER)
            jobs, source_meta = make_jobs(tmp, 3)

            # The real grace period is 5s; the escalation is what is under
            # test, not how long we are willing to wait for it.
            with mock.patch.object(gpu, "_TERMINATE_GRACE_SECONDS", 0.2):
                seen = []
                start = time.monotonic()
                outcomes = gpu.convert_batch(
                    jobs, 85, source_meta, helper=helper,
                    on_result=lambda src, outcome: seen.append(src),
                    should_cancel=lambda: bool(seen),
                )
                elapsed = time.monotonic() - start

            # Well inside the helper's `sleep 10`: proof the kill escalation
            # ran rather than the process being waited out.
            self.assertLess(elapsed, 5)
            self.assertEqual(outcomes[jobs[0][0]].status, "converted")
            for source, _ in jobs[1:]:
                self.assertNotIn(source, outcomes)


if __name__ == "__main__":
    unittest.main()
