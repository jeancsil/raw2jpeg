"""Runs a conversion off the UI thread.

The worker owns no widgets and imports nothing from `window`. Everything it
has to say leaves through `event`; Qt marshals that into the main thread,
which is the only place widgets may be touched.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional, Set

from PySide6.QtCore import QThread, Signal

from .. import runner


class ConversionWorker(QThread):
    event = Signal(object)
    finished_with_code = Signal(int)

    def __init__(
        self, *, src: Path, dst: Path, quality: int,
        only: Optional[Set[Path]] = None, parent=None,
    ) -> None:
        super().__init__(parent)
        self._src = src
        self._dst = dst
        self._quality = quality
        self._only = only
        self._cancelled = False

    def cancel(self) -> None:
        """Safe to call from the UI thread: a bool write, checked between files."""
        self._cancelled = True

    def run(self) -> None:
        try:
            code = runner.run(
                src=self._src,
                dst=self._dst,
                quality=self._quality,
                jobs=os.cpu_count() or 1,
                backend="auto",
                force=False,
                dry_run=False,
                manifest_path=None,
                quiet=True,          # console output is meaningless in a GUI
                verbose=False,
                progress=self.event.emit,
                should_cancel=lambda: self._cancelled,
                only=self._only,
            )
        except Exception as exc:                      # noqa: BLE001
            # A crash here would otherwise kill the thread silently and leave
            # the window stuck on "Converting…" forever.
            import sys
            from .. import progress as progress_mod
            print(f"raw2jpeg: conversion crashed: {exc}", file=sys.stderr)
            self.event.emit(progress_mod.Done(
                converted=0, skipped=0, failed=0,
                manifest=self._dst / "manifest.csv", cancelled=False, error=str(exc),
            ))
            self.finished_with_code.emit(1)
            return
        self.finished_with_code.emit(code)
