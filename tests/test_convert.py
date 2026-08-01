import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from photoconv import convert, metadata


def _source_meta(**overrides):
    base = dict(capture_date=datetime(2025, 7, 11, 9, 33, 47), width=5184, height=3456, orientation=None)
    base.update(overrides)
    return metadata.ImageMetadata(**base)


def _writing_sips(payload=b"jpeg bytes", returncode=0, stderr=""):
    """A fake subprocess.run that writes to whatever path it was handed via --out.

    Honouring --out rather than assuming the final destination keeps these
    tests honest: convert_one writes to a temporary file and only renames it
    into place after verification passes, so a stub hardcoding the
    destination would be testing behaviour the code no longer has.
    """

    def fake(*args, **kwargs):
        argv = args[0]
        out = Path(argv[argv.index("--out") + 1])
        out.write_bytes(payload)
        result = unittest.mock.Mock()
        result.returncode = returncode
        result.stderr = stderr
        return result

    return fake


class ConvertOneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = Path(self.tmp.name) / "IMG_5489.CR2"
        self.source.write_bytes(b"not a real raw file, just needs to exist")
        self.dest = Path(self.tmp.name) / "out" / "2025-07-11_IMG_5489.jpg"
        self.dest.parent.mkdir()

    @patch("photoconv.convert.metadata_mod.get_metadata")
    @patch("photoconv.convert.subprocess.run")
    def test_successful_conversion(self, mock_run, mock_get_metadata):
        mock_run.side_effect = _writing_sips()
        mock_get_metadata.return_value = metadata.ImageMetadata(
            capture_date=datetime(2025, 7, 11, 9, 33, 47), width=5184, height=3456, orientation=None,
        )

        outcome = convert.convert_one(self.source, self.dest, 85, _source_meta())

        self.assertEqual(outcome.status, "converted")
        self.assertGreater(outcome.dest_bytes, 0)
        self.assertTrue(self.dest.exists())

    @patch("photoconv.convert.subprocess.run")
    def test_sips_nonzero_exit_is_a_failure_and_cleans_up(self, mock_run):
        # sips may still have written a partial file before failing
        mock_run.side_effect = _writing_sips(
            payload=b"", returncode=13, stderr="Error: Cannot extract image from file."
        )

        outcome = convert.convert_one(self.source, self.dest, 85, _source_meta())

        self.assertEqual(outcome.status, "failed")
        self.assertIn("sips conversion failed", outcome.error)
        self.assertFalse(self.dest.exists())

    @patch("photoconv.convert.subprocess.run")
    def test_zero_exit_but_no_output_file_is_a_failure(self, mock_run):
        # Verified sips quirk: converting from a nonexistent source exits 0
        # but writes nothing and warns on stderr.
        result = unittest.mock.Mock()
        result.returncode = 0
        result.stderr = "Warning: not a valid file - skipping"
        mock_run.return_value = result

        outcome = convert.convert_one(self.source, self.dest, 85, _source_meta())

        self.assertEqual(outcome.status, "failed")
        self.assertIn("no output", outcome.error)

    @patch("photoconv.convert.metadata_mod.get_metadata")
    @patch("photoconv.convert.subprocess.run")
    def test_dimension_mismatch_fails_and_deletes_output(self, mock_run, mock_get_metadata):
        mock_run.side_effect = _writing_sips()
        mock_get_metadata.return_value = metadata.ImageMetadata(
            capture_date=datetime(2025, 7, 11, 9, 33, 47), width=100, height=100, orientation=None,
        )

        outcome = convert.convert_one(self.source, self.dest, 85, _source_meta())

        self.assertEqual(outcome.status, "failed")
        self.assertIn("dimension mismatch", outcome.error)
        self.assertFalse(self.dest.exists())

    @patch("photoconv.convert.metadata_mod.get_metadata")
    @patch("photoconv.convert.subprocess.run")
    def test_rotated_dimensions_wxh_swap_is_accepted(self, mock_run, mock_get_metadata):
        mock_run.side_effect = _writing_sips()
        # Source is 5184x3456; output reports the swapped orientation.
        mock_get_metadata.return_value = metadata.ImageMetadata(
            capture_date=datetime(2025, 7, 11, 9, 33, 47), width=3456, height=5184, orientation=6,
        )

        outcome = convert.convert_one(self.source, self.dest, 85, _source_meta())

        self.assertEqual(outcome.status, "converted")

    @patch("photoconv.convert.metadata_mod.get_metadata")
    @patch("photoconv.convert.subprocess.run")
    def test_capture_date_lost_fails_verification(self, mock_run, mock_get_metadata):
        mock_run.side_effect = _writing_sips()
        mock_get_metadata.return_value = metadata.ImageMetadata(
            capture_date=None, width=5184, height=3456, orientation=None,
        )

        outcome = convert.convert_one(self.source, self.dest, 85, _source_meta())

        self.assertEqual(outcome.status, "failed")
        self.assertIn("capture date", outcome.error)

    @patch("photoconv.convert.metadata_mod.get_metadata")
    @patch("photoconv.convert.subprocess.run")
    def test_source_with_no_capture_date_does_not_require_one_in_output(self, mock_run, mock_get_metadata):
        mock_run.side_effect = _writing_sips()
        mock_get_metadata.return_value = metadata.ImageMetadata(
            capture_date=None, width=5184, height=3456, orientation=None,
        )

        outcome = convert.convert_one(self.source, self.dest, 85, _source_meta(capture_date=None))

        self.assertEqual(outcome.status, "converted")


class AtomicOutputTest(unittest.TestCase):
    """The destination path must only ever hold a fully verified image.

    runner skips a source whose destination already exists, without
    re-verifying it. If an interrupted or failed conversion could leave a
    partial file at the final path, every subsequent run would skip it and
    report success over a corrupt image — the worst outcome for this tool,
    since the originals may be deleted afterwards.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = Path(self.tmp.name) / "IMG_5489.CR2"
        self.source.write_bytes(b"raw")
        self.outdir = Path(self.tmp.name) / "out"
        self.outdir.mkdir()
        self.dest = self.outdir / "2025-07-11_IMG_5489.jpg"

    def _leftovers(self):
        return [p.name for p in self.outdir.iterdir() if p != self.dest]

    @patch("photoconv.convert.metadata_mod.get_metadata")
    @patch("photoconv.convert.subprocess.run")
    def test_sips_does_not_write_to_the_destination_path(self, mock_run, mock_get_metadata):
        seen = {}

        def capture(*args, **kwargs):
            argv = args[0]
            seen["out"] = Path(argv[argv.index("--out") + 1])
            seen["out"].write_bytes(b"jpeg bytes")
            result = unittest.mock.Mock()
            result.returncode = 0
            result.stderr = ""
            return result

        mock_run.side_effect = capture
        mock_get_metadata.return_value = _source_meta()

        convert.convert_one(self.source, self.dest, 85, _source_meta())

        self.assertNotEqual(seen["out"], self.dest, "sips wrote straight to the destination")
        self.assertTrue(self.dest.exists())
        self.assertEqual(self._leftovers(), [], "temp file left behind after success")

    @patch("photoconv.convert.metadata_mod.get_metadata")
    @patch("photoconv.convert.subprocess.run")
    def test_verification_failure_leaves_no_file_and_no_temp(self, mock_run, mock_get_metadata):
        mock_run.side_effect = _writing_sips()
        mock_get_metadata.return_value = metadata.ImageMetadata(
            capture_date=None, width=9, height=9, orientation=None,
        )

        outcome = convert.convert_one(self.source, self.dest, 85, _source_meta())

        self.assertEqual(outcome.status, "failed")
        self.assertFalse(self.dest.exists(), "failed conversion left a file at the destination")
        self.assertEqual(self._leftovers(), [], "failed conversion left a temp file behind")

    @patch("photoconv.convert.subprocess.run")
    def test_crashed_sips_leaves_no_temp_behind(self, mock_run):
        mock_run.side_effect = _writing_sips(payload=b"half a jp", returncode=1, stderr="boom")

        outcome = convert.convert_one(self.source, self.dest, 85, _source_meta())

        self.assertEqual(outcome.status, "failed")
        self.assertFalse(self.dest.exists())
        self.assertEqual(self._leftovers(), [])


if __name__ == "__main__":
    unittest.main()
