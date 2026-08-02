"""Progress events emitted during a run, and the console renderer for them.

`runner` describes what happened; this module decides how it is shown. That
split is what lets the GUI receive structured events without the runner
knowing a GUI exists, and without either side parsing the other's text.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, TextIO, Union


@dataclass(frozen=True)
class Scanning:
    """Discovery finished."""
    raw_count: int
    non_raw_count: int


@dataclass(frozen=True)
class MetadataRead:
    """One source's metadata has been read. `index` is 1-based."""
    index: int
    total: int
    source: Path


@dataclass(frozen=True)
class Planned:
    """Planning finished; conversion is about to start."""
    to_convert: int
    skipped: int
    collisions: int


@dataclass(frozen=True)
class FileDone:
    """One conversion finished. `status` is "converted" or "failed"."""
    index: int
    total: int
    source: Path
    dest: Path
    status: str
    error: str = ""


@dataclass(frozen=True)
class Done:
    """The run finished (or was cancelled); the manifest is written."""
    converted: int
    skipped: int
    failed: int
    manifest: Path
    cancelled: bool = False
    error: Optional[str] = None


Event = Union[Scanning, MetadataRead, Planned, FileDone, Done]
ProgressCallback = Callable[[Event], None]
ShouldCancel = Callable[[], bool]


class ConsoleReporter:
    """Renders events exactly as the CLI printed them before this existed.

    `verbose` and `quiet` mirror the existing flags. Notes that were printed
    inline by the runner (skips, mtime fallbacks) arrive as events carrying
    their own text, so this class holds no policy about which are worth
    showing beyond the verbosity flags.
    """

    def __init__(
        self,
        quiet: bool = False,
        verbose: bool = False,
        stdout: Optional[TextIO] = None,
        stderr: Optional[TextIO] = None,
    ) -> None:
        self.quiet = quiet
        self.verbose = verbose
        self._out = stdout if stdout is not None else sys.stdout
        self._err = stderr if stderr is not None else sys.stderr

    def __call__(self, event: Event) -> None:
        if self.quiet:
            return
        if isinstance(event, FileDone):
            if event.status == "converted":
                print(f"converted: {event.source.name} -> {event.dest.name}", file=self._out)
            else:
                print(f"failed: {event.source.name}: {event.error}", file=self._err)
        elif isinstance(event, Done):
            print(
                f"done: {event.converted} converted, {event.skipped} skipped, "
                f"{event.failed} failed. manifest: {event.manifest}",
                file=self._out,
            )
