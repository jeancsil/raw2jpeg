import csv
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE = REPO_ROOT / "samples" / "IMG_5489.CR2"

sys.path.insert(0, str(REPO_ROOT))

from photoconv import metadata, runner


@unittest.skipUnless(SAMPLE.exists(), "samples/IMG_5489.CR2 not present (samples/ is gitignored)")
class RealConversionTest(unittest.TestCase):
    """Converts the real sample CR2 with the real `sips` binary — the one
    test that exercises the actual RAW decode path end to end.
    """

    def test_convert_real_sample_and_verify_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            dst = Path(tmp) / "dst"
            shutil.copy(SAMPLE, src / SAMPLE.name)

            exit_code = runner.run(
                src=src, dst=dst, quality=85, jobs=1, force=False, dry_run=False,
                manifest_path=None, quiet=True, verbose=False,
            )

            self.assertEqual(exit_code, 0)

            outputs = list(dst.glob("*.jpg"))
            self.assertEqual(len(outputs), 1)
            output = outputs[0]
            self.assertEqual(output.name, "2025-07-11_IMG_5489.jpg")
            self.assertGreater(output.stat().st_size, 0)

            out_meta = metadata.get_metadata(output)
            self.assertEqual(out_meta.capture_date.strftime("%Y-%m-%d"), "2025-07-11")
            self.assertEqual((out_meta.width, out_meta.height), (5184, 3456))

            manifest_path = dst / "manifest.csv"
            self.assertTrue(manifest_path.exists())
            with manifest_path.open(newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["status"], "converted")
            self.assertEqual(rows[0]["dest"], str(output))
            source_bytes = int(rows[0]["source_bytes"])
            dest_bytes = int(rows[0]["dest_bytes"])
            self.assertGreater(source_bytes, dest_bytes)  # JPEG should be far smaller than the CR2


if __name__ == "__main__":
    unittest.main()
