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
