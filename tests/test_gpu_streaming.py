import os
import sys
import time
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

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


if __name__ == "__main__":
    unittest.main()
