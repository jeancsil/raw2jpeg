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
            if event.error:
                self.status.setText(f"Error: {event.error}")
                self.reveal.setVisible(False)
            else:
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
