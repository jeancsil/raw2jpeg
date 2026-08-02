import unittest
from pathlib import Path

from PySide6.QtWidgets import QApplication

from raw2jpeg import progress
from raw2jpeg.gui.window import MainWindow

_app = QApplication.instance() or QApplication([])


class MainWindowSmokeTests(unittest.TestCase):
    def test_window_handles_every_progress_event(self):
        window = MainWindow()
        window.show()  # isVisible() requires the ancestor chain to be shown
        window._on_event(progress.Scanning(raw_count=2, non_raw_count=1))
        window._on_event(progress.MetadataRead(index=1, total=2, source=Path("/a.CR2")))
        window._on_event(progress.Planned(to_convert=2, skipped=0, collisions=0))
        window._on_event(progress.FileDone(
            index=1, total=2, source=Path("/a.CR2"), dest=Path("/a.jpg"), status="converted",
        ))
        window._on_event(progress.Done(
            converted=1, skipped=0, failed=0, manifest=Path("/out/manifest.csv"),
        ))
        self.assertTrue(window.reveal.isVisible())

    def test_window_shows_error_not_fake_cancellation(self):
        window = MainWindow()
        window.show()
        window._on_event(progress.Done(
            converted=0, skipped=0, failed=0, manifest=Path("/out/manifest.csv"),
            error="boom",
        ))
        self.assertIn("Error: boom", window.status.text())
        self.assertFalse(window.reveal.isVisible())
