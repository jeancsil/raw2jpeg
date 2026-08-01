import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from photoconv import metadata

# Captured verbatim from a real run against samples/IMG_5489.CR2:
#   sips -g creation -g make -g model -g pixelWidth -g pixelHeight -g orientation FILE
REAL_SAMPLE_OUTPUT = """/Users/jeancsil/code/photos/samples/IMG_5489.CR2
  creation: 2025:07:11 09:33:47
  make: Canon
  model: Canon EOS 1300D
  pixelWidth: 5184
  pixelHeight: 3456
  orientation: <nil>
"""

MISSING_FILE_STDOUT = ""  # sips warns on stderr, stdout is empty


class ParseSipsOutputTest(unittest.TestCase):
    def test_parses_real_sample_output(self):
        fields = metadata.parse_sips_get_output(REAL_SAMPLE_OUTPUT)

        self.assertEqual(fields["creation"], "2025:07:11 09:33:47")
        self.assertEqual(fields["make"], "Canon")
        self.assertEqual(fields["model"], "Canon EOS 1300D")
        self.assertEqual(fields["pixelWidth"], "5184")
        self.assertEqual(fields["pixelHeight"], "3456")

    def test_nil_value_becomes_none(self):
        fields = metadata.parse_sips_get_output(REAL_SAMPLE_OUTPUT)

        self.assertIn("orientation", fields)
        self.assertIsNone(fields["orientation"])

    def test_empty_output_yields_empty_dict(self):
        self.assertEqual(metadata.parse_sips_get_output(MISSING_FILE_STDOUT), {})

    def test_ignores_blank_lines(self):
        text = "/x.jpg\n  pixelWidth: 100\n\n  pixelHeight: 200\n"
        fields = metadata.parse_sips_get_output(text)
        self.assertEqual(fields["pixelWidth"], "100")
        self.assertEqual(fields["pixelHeight"], "200")


class GetMetadataTest(unittest.TestCase):
    @patch("photoconv.metadata.subprocess.run")
    def test_returns_typed_metadata_from_real_sample_text(self, mock_run):
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = REAL_SAMPLE_OUTPUT
        mock_run.return_value.stderr = ""

        result = metadata.get_metadata(Path("samples/IMG_5489.CR2"))

        self.assertEqual(result.capture_date, datetime(2025, 7, 11, 9, 33, 47))
        self.assertEqual(result.width, 5184)
        self.assertEqual(result.height, 3456)
        self.assertIsNone(result.orientation)

    @patch("photoconv.metadata.subprocess.run")
    def test_raises_on_nonzero_exit(self, mock_run):
        mock_run.return_value.returncode = 13
        mock_run.return_value.stdout = ""
        mock_run.return_value.stderr = "Error: Cannot extract image from file."

        with self.assertRaises(metadata.MetadataError):
            metadata.get_metadata(Path("bad.CR2"))

    @patch("photoconv.metadata.subprocess.run")
    def test_raises_on_missing_file_despite_zero_exit(self, mock_run):
        # Verified behavior: `sips -g` on a nonexistent file exits 0 and
        # writes only a warning to stderr, with empty stdout.
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = ""
        mock_run.return_value.stderr = "Warning: /nope.CR2 not a valid file - skipping"

        with self.assertRaises(metadata.MetadataError):
            metadata.get_metadata(Path("/nope.CR2"))

    @patch("photoconv.metadata.subprocess.run")
    def test_missing_capture_date_is_none_not_an_error(self, mock_run):
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = (
            "/x.jpg\n  creation: <nil>\n  pixelWidth: 100\n  pixelHeight: 200\n  orientation: <nil>\n"
        )
        mock_run.return_value.stderr = ""

        result = metadata.get_metadata(Path("x.jpg"))

        self.assertIsNone(result.capture_date)
        self.assertEqual(result.width, 100)


if __name__ == "__main__":
    unittest.main()
