import csv
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from photoconv import convert as convert_mod
from photoconv import metadata as metadata_mod
from photoconv import runner


class DiscoverTest(unittest.TestCase):
    def test_splits_raw_and_non_raw_and_ignores_appledouble(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "IMG_0001.CR2").write_bytes(b"raw")
            (root / "IMG_0002.cr2").write_bytes(b"raw")  # lowercase extension
            (root / "notes.txt").write_bytes(b"text")
            (root / "._IMG_0001.CR2").write_bytes(b"sidecar junk")
            sub = root / "101CANON"
            sub.mkdir()
            (sub / "IMG_0003.CR2").write_bytes(b"raw")

            raw_files, non_raw_files = runner.discover(root)

            raw_names = sorted(p.name for p in raw_files)
            self.assertEqual(raw_names, ["IMG_0001.CR2", "IMG_0002.cr2", "IMG_0003.CR2"])
            self.assertEqual([p.name for p in non_raw_files], ["notes.txt"])


class DstSafetyTest(unittest.TestCase):
    def test_refuses_dst_equal_to_src(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            with self.assertRaises(ValueError):
                runner.check_dst_safety(src, src)

    def test_refuses_dst_nested_in_src(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            dst = src / "out"
            with self.assertRaises(ValueError):
                runner.check_dst_safety(src, dst)

    def test_allows_sibling_dst(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            dst = Path(tmp) / "dst"
            src.mkdir()
            runner.check_dst_safety(src, dst)  # should not raise


class PlanConversionsTest(unittest.TestCase):
    def test_skip_existing_unless_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "dst"
            dst.mkdir()
            source = Path(tmp) / "IMG_0001.CR2"
            source.write_bytes(b"raw")
            existing = dst / "2025-07-11_IMG_0001.jpg"
            existing.write_bytes(b"already here")
            capture_date = datetime(2025, 7, 11, 9, 33, 47)

            items = runner.plan_conversions([source], dst, {source: capture_date}, force=False)
            self.assertEqual(items[0].action, "skip_exists")

            items_forced = runner.plan_conversions([source], dst, {source: capture_date}, force=True)
            self.assertEqual(items_forced[0].action, "convert")

    def test_converts_when_no_existing_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "dst"
            source = Path(tmp) / "IMG_0002.CR2"
            source.write_bytes(b"raw")
            capture_date = datetime(2025, 7, 11, 9, 33, 47)

            items = runner.plan_conversions([source], dst, {source: capture_date}, force=False)

            self.assertEqual(items[0].action, "convert")
            self.assertEqual(items[0].dest, dst / "2025-07-11_IMG_0002.jpg")

    def test_collision_between_distinct_sources_fails_loudly_even_with_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "dst"
            a = Path(tmp) / "100CANON" / "IMG_0001.CR2"
            b = Path(tmp) / "101CANON" / "IMG_0001.CR2"
            a.parent.mkdir()
            b.parent.mkdir()
            a.write_bytes(b"raw")
            b.write_bytes(b"raw")
            capture_date = datetime(2025, 7, 11, 9, 33, 47)
            dates = {a: capture_date, b: capture_date}

            items = runner.plan_conversions([a, b], dst, dates, force=False)
            self.assertTrue(all(i.action == "fail_collision" for i in items))

            items_forced = runner.plan_conversions([a, b], dst, dates, force=True)
            self.assertTrue(all(i.action == "fail_collision" for i in items_forced))

    def test_mtime_fallback_is_flagged_on_the_plan_item(self):
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "dst"
            source = Path(tmp) / "IMG_0003.CR2"
            source.write_bytes(b"raw")

            items = runner.plan_conversions([source], dst, {source: None}, force=False)

            self.assertEqual(items[0].date_source, "mtime")


class ManifestTest(unittest.TestCase):
    def test_writes_expected_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.csv"
            rows = [
                runner.ManifestRow(
                    source="/src/a.CR2", dest="/dst/2025-07-11_a.jpg",
                    source_bytes=1000, dest_bytes=400, ratio="0.400",
                    status="converted", error="",
                ),
                runner.ManifestRow(
                    source="/src/b.CR2", dest="/dst/2025-07-11_b.jpg",
                    source_bytes=1000, dest_bytes=0, ratio="",
                    status="failed", error="dimension mismatch",
                ),
            ]

            runner.write_manifest(rows, path)

            with path.open(newline="") as fh:
                reader = list(csv.DictReader(fh))

            self.assertEqual(reader[0]["source"], "/src/a.CR2")
            self.assertEqual(reader[0]["status"], "converted")
            self.assertEqual(reader[1]["status"], "failed")
            self.assertEqual(reader[1]["error"], "dimension mismatch")
            self.assertEqual(
                list(reader[0].keys()),
                ["source", "dest", "source_bytes", "dest_bytes", "ratio", "status", "error"],
            )


class RunDryRunTest(unittest.TestCase):
    """Exercises runner.run() end-to-end with sips mocked out, so these
    stay hermetic and fast (no dependency on real sips/image decoding).
    """

    def _stub_metadata(self, path):
        return metadata_mod.ImageMetadata(
            capture_date=datetime(2025, 7, 11, 9, 33, 47), width=100, height=80, orientation=None,
        )

    @patch("photoconv.runner.metadata_mod.get_metadata")
    def test_dry_run_writes_nothing(self, mock_get_metadata):
        mock_get_metadata.side_effect = self._stub_metadata
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            dst = Path(tmp) / "dst"
            for i in range(3):
                (src / f"IMG_{i:04d}.CR2").write_bytes(b"raw")

            exit_code = runner.run(
                src=src, dst=dst, quality=85, jobs=2, force=False, dry_run=True,
                manifest_path=None, quiet=True, verbose=False,
            )

            self.assertEqual(exit_code, 0)
            self.assertFalse(dst.exists())

    @patch("photoconv.runner.metadata_mod.get_metadata")
    @patch("photoconv.runner.convert_mod.convert_one")
    def test_real_run_converts_and_writes_manifest(self, mock_convert_one, mock_get_metadata):
        mock_get_metadata.side_effect = self._stub_metadata

        def fake_convert(source, dest, quality, source_meta):
            dest.write_bytes(b"jpeg")
            return convert_mod.ConvertOutcome(status="converted", dest_bytes=4)

        mock_convert_one.side_effect = fake_convert

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            dst = Path(tmp) / "dst"
            (src / "IMG_0001.CR2").write_bytes(b"raw bytes here")

            exit_code = runner.run(
                src=src, dst=dst, quality=85, jobs=2, force=False, dry_run=False,
                manifest_path=None, quiet=True, verbose=False,
            )

            self.assertEqual(exit_code, 0)
            manifest_path = dst / "manifest.csv"
            self.assertTrue(manifest_path.exists())
            with manifest_path.open(newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["status"], "converted")
            self.assertEqual(rows[0]["dest"], str(dst / "2025-07-11_IMG_0001.jpg"))

    @patch("photoconv.runner.metadata_mod.get_metadata")
    def test_non_raw_files_are_skipped_with_manifest_note(self, mock_get_metadata):
        mock_get_metadata.side_effect = self._stub_metadata
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            dst = Path(tmp) / "dst"
            (src / "readme.txt").write_bytes(b"hi")

            exit_code = runner.run(
                src=src, dst=dst, quality=85, jobs=1, force=False, dry_run=False,
                manifest_path=None, quiet=True, verbose=False,
            )

            self.assertEqual(exit_code, 0)
            with (dst / "manifest.csv").open(newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(rows[0]["status"], "skipped")
            self.assertEqual(rows[0]["error"], "not a RAW file")


if __name__ == "__main__":
    unittest.main()
