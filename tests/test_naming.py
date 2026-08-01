import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from photoconv import naming


class OutputFilenameTest(unittest.TestCase):
    def test_uses_exif_capture_date(self):
        source = Path("/card/DCIM/100CANON/IMG_5489.CR2")
        capture_date = datetime(2025, 7, 11, 9, 33, 47)

        result = naming.output_filename(source, capture_date)

        self.assertEqual(result.filename, "2025-07-11_IMG_5489.jpg")
        self.assertEqual(result.date_source, "exif")

    def test_falls_back_to_mtime_when_no_exif_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "IMG_0001.CR2"
            source.write_bytes(b"fake raw bytes")
            mtime = datetime(2024, 3, 5, 12, 0, 0).timestamp()
            os.utime(source, (mtime, mtime))

            result = naming.output_filename(source, None)

            self.assertEqual(result.filename, "2024-03-05_IMG_0001.jpg")
            self.assertEqual(result.date_source, "mtime")

    def test_different_sources_can_derive_identical_names(self):
        # naming.py is a pure per-file function; it has no visibility into
        # sibling files, so two sources with the same capture date and stem
        # (e.g. duplicate basenames from different card subfolders) collide
        # here. Detecting and refusing that collision is runner.py's job
        # (see plan_conversions / test_runner.py) — this test documents why
        # that cross-file check is necessary.
        capture_date = datetime(2025, 7, 11, 9, 33, 47)
        a = Path("/card/100CANON/IMG_5489.CR2")
        b = Path("/card/101CANON/IMG_5489.CR2")

        result_a = naming.output_filename(a, capture_date)
        result_b = naming.output_filename(b, capture_date)

        self.assertEqual(result_a.filename, result_b.filename)

    def test_filename_sorts_chronologically(self):
        early = naming.output_filename(Path("a.CR2"), datetime(2025, 1, 2))
        late = naming.output_filename(Path("b.CR2"), datetime(2025, 12, 30))

        self.assertLess(early.filename, late.filename)


if __name__ == "__main__":
    unittest.main()
