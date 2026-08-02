"""Discovery, skip/force logic, parallel orchestration, and the manifest.

This is the only module that touches multiple files at once, so it is also
the only place that can see cross-file concerns like naming collisions.
"""

from __future__ import annotations

import concurrent.futures
import csv
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set

from . import convert as convert_mod
from . import gpu as gpu_mod
from . import metadata as metadata_mod
from . import naming
from . import progress as progress_mod

RAW_EXTENSIONS = {
    ".cr2", ".cr3", ".nef", ".arw", ".dng", ".raf",
    ".orf", ".rw2", ".pef", ".srw", ".erf", ".kdc",
    ".mos", ".nrw", ".rwl", ".srf", ".x3f",
}

APPLE_DOUBLE_PREFIX = "._"

MANIFEST_FIELDS = ["source", "dest", "source_bytes", "dest_bytes", "ratio", "status", "error"]


@dataclass
class ManifestRow:
    source: str
    dest: str
    source_bytes: int
    dest_bytes: int
    ratio: str
    status: str  # "converted" | "skipped" | "failed"
    error: str = ""


@dataclass
class PlanItem:
    source: Path
    dest: Path
    action: str  # "convert" | "skip_exists" | "fail_collision"
    date_source: str = "exif"
    reason: str = ""


def is_apple_double(path: Path) -> bool:
    return path.name.startswith(APPLE_DOUBLE_PREFIX)


def is_raw_file(path: Path) -> bool:
    return path.suffix.lower() in RAW_EXTENSIONS


def discover(src: Path) -> tuple[List[Path], List[Path]]:
    """Walk `src` and split files into (raw_files, non_raw_files).

    AppleDouble sidecars (`._*`) are ignored entirely — not returned in
    either list, not counted, not reported.
    """
    raw_files: List[Path] = []
    non_raw_files: List[Path] = []
    for path in sorted(src.rglob("*")):
        if not path.is_file() or is_apple_double(path):
            continue
        (raw_files if is_raw_file(path) else non_raw_files).append(path)
    return raw_files, non_raw_files


def check_dst_safety(src: Path, dst: Path) -> None:
    """Refuse to run if DST equals, or is nested inside, SRC."""
    src_r = src.resolve()
    dst_r = dst.resolve()
    if dst_r == src_r or src_r in dst_r.parents:
        raise ValueError(f"refusing to run: DST ({dst}) is equal to or nested inside SRC ({src})")


def plan_conversions(
    raw_files: List[Path],
    dst: Path,
    capture_dates: Dict[Path, Optional[object]],
    force: bool,
) -> List[PlanItem]:
    """Decide, per source, whether to convert, skip (already exists), or
    fail loudly (two different sources computed the same output name).

    Collision detection always wins over the exists/force check: --force
    is for re-running your own idempotent output, not for resolving a
    genuine collision between two distinct sources.
    """
    dest_names: Dict[str, List[Path]] = {}
    prepared: List[tuple[Path, Path, str]] = []
    for src in raw_files:
        name_result = naming.output_filename(src, capture_dates.get(src))
        dest = dst / name_result.filename
        dest_names.setdefault(name_result.filename, []).append(src)
        prepared.append((src, dest, name_result.date_source))

    collided = {name for name, sources in dest_names.items() if len(sources) > 1}

    items: List[PlanItem] = []
    for src, dest, date_source in prepared:
        if dest.name in collided:
            others = [str(s) for s in dest_names[dest.name] if s != src]
            items.append(PlanItem(
                source=src, dest=dest, action="fail_collision", date_source=date_source,
                reason=f"output name collision with: {', '.join(others)}",
            ))
        elif dest.exists() and not force:
            items.append(PlanItem(
                source=src, dest=dest, action="skip_exists", date_source=date_source,
                reason="output already exists",
            ))
        else:
            items.append(PlanItem(source=src, dest=dest, action="convert", date_source=date_source))
    return items


def _safe_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _ratio(source_bytes: int, dest_bytes: int) -> str:
    if source_bytes <= 0 or dest_bytes <= 0:
        return ""
    return f"{dest_bytes / source_bytes:.3f}"


def write_manifest(rows: List[ManifestRow], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=MANIFEST_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({
                "source": row.source,
                "dest": row.dest,
                "source_bytes": row.source_bytes,
                "dest_bytes": row.dest_bytes,
                "ratio": row.ratio,
                "status": row.status,
                "error": row.error,
            })


def select_backend(requested: str) -> tuple[str, str]:
    """Resolve "auto" to a concrete backend, and say why.

    Returns (backend, note). The note is printed unless quiet, because a
    silent fallback from gpu to sips looks indistinguishable from the GPU
    build having made no difference.
    """
    if requested == "sips":
        return "sips", ""
    if requested == "gpu":
        if gpu_mod.is_available():
            return "gpu", ""
        raise FileNotFoundError(
            "--backend gpu requested but the helper is unavailable. "
            "Build it with `make build`, or use --backend sips."
        )
    if gpu_mod.is_available():
        return "gpu", "backend: gpu (Core Image / Metal)"
    return "sips", "backend: sips (GPU helper not built; `make build` is ~4x faster)"


def run(
    src: Path,
    dst: Path,
    quality: int,
    jobs: int,
    force: bool,
    dry_run: bool,
    manifest_path: Optional[Path],
    quiet: bool,
    verbose: bool,
    backend: str = "auto",
    progress: Optional[progress_mod.ProgressCallback] = None,
    should_cancel: Optional[progress_mod.ShouldCancel] = None,
    only: Optional[Set[Path]] = None,
) -> int:
    """Convert every RAW file under `src` into `dst`, and write a manifest.

    `progress` receives structured events; when it is None the CLI's own
    console reporter is used, which prints exactly what this function used
    to print itself. `should_cancel` is polled between files, so a cancelled
    run still finishes the file in flight and still writes a manifest for
    everything it completed. `only` restricts the run to specific sources
    while leaving discovery, naming and collision detection unchanged.
    """
    if not os.path.exists(metadata_mod.SIPS_BIN):
        raise FileNotFoundError(f"sips not found at {metadata_mod.SIPS_BIN}; is this macOS?")

    check_dst_safety(src, dst)

    report = progress if progress is not None else progress_mod.ConsoleReporter(
        quiet=quiet, verbose=verbose
    )
    cancelled = False

    active_backend, backend_note = select_backend(backend)
    if backend_note and not quiet:
        print(backend_note)

    raw_files, non_raw_files = discover(src)

    if only is not None:
        wanted = {Path(p).resolve() for p in only}
        raw_files = [f for f in raw_files if f.resolve() in wanted]
        non_raw_files = [f for f in non_raw_files if f.resolve() in wanted]

    report(progress_mod.Scanning(raw_count=len(raw_files), non_raw_count=len(non_raw_files)))

    # Read metadata in parallel. Each read spawns `sips -g`, so this is
    # dominated by process startup rather than CPU — threads are enough, and
    # serially this was over half the wall-clock of a GPU-backed run.
    source_meta: Dict[Path, Optional[metadata_mod.ImageMetadata]] = {}
    meta_errors: Dict[Path, str] = {}

    def _read_meta(f: Path):
        try:
            return f, metadata_mod.get_metadata(f), None
        except metadata_mod.MetadataError as exc:
            return f, None, str(exc)

    if raw_files:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
            for index, (f, meta, err) in enumerate(pool.map(_read_meta, raw_files), start=1):
                source_meta[f] = meta
                if err is not None:
                    meta_errors[f] = err
                report(progress_mod.MetadataRead(index=index, total=len(raw_files), source=f))

    capture_dates = {f: (m.capture_date if m else None) for f, m in source_meta.items()}
    items = plan_conversions(raw_files, dst, capture_dates, force)

    rows: List[ManifestRow] = []

    for f in non_raw_files:
        rows.append(ManifestRow(
            source=str(f), dest="", source_bytes=_safe_size(f), dest_bytes=0,
            ratio="", status="skipped", error="not a RAW file",
        ))
        if verbose and not quiet:
            print(f"skip (non-RAW): {f}")

    to_convert: List[PlanItem] = []
    for item in items:
        if item.source in meta_errors:
            rows.append(ManifestRow(
                source=str(item.source), dest=str(item.dest),
                source_bytes=_safe_size(item.source), dest_bytes=0,
                ratio="", status="failed", error=meta_errors[item.source],
            ))
            continue
        if item.action == "skip_exists":
            rows.append(ManifestRow(
                source=str(item.source), dest=str(item.dest),
                source_bytes=_safe_size(item.source), dest_bytes=_safe_size(item.dest),
                ratio=_ratio(_safe_size(item.source), _safe_size(item.dest)),
                status="skipped", error=item.reason,
            ))
            if verbose and not quiet:
                print(f"skip (exists): {item.source} -> {item.dest}")
        elif item.action == "fail_collision":
            rows.append(ManifestRow(
                source=str(item.source), dest=str(item.dest),
                source_bytes=_safe_size(item.source), dest_bytes=0,
                ratio="", status="failed", error=item.reason,
            ))
        else:
            if item.date_source == "mtime" and verbose and not quiet:
                print(f"note: {item.source} has no EXIF capture date, using file mtime")
            to_convert.append(item)

    n_collisions = sum(1 for i in items if i.action == "fail_collision")

    report(progress_mod.Planned(
        to_convert=len(to_convert),
        skipped=sum(1 for r in rows if r.status == "skipped"),
        collisions=n_collisions,
    ))

    if dry_run:
        if not quiet:
            _print_dry_run_summary(src, dst, raw_files, non_raw_files, to_convert, items, meta_errors)
        return 1 if (meta_errors or n_collisions) else 0

    if to_convert:
        dst.mkdir(parents=True, exist_ok=True)

    # Conversions finish out of order once cancellation is possible, so their
    # rows are held by input position and flattened below. Without that the
    # manifest would list the same inputs in a different order every run.
    conversion_rows: Dict[int, ManifestRow] = {}

    def _record(
        item: PlanItem,
        outcome: convert_mod.ConvertOutcome,
        position: int,
        index: int,
        total: int,
    ) -> None:
        """`position` is the input position (manifest order); `index` is the
        1-based count of files finished so far (progress order)."""
        src_bytes = _safe_size(item.source)
        conversion_rows[position] = ManifestRow(
            source=str(item.source), dest=str(item.dest),
            source_bytes=src_bytes, dest_bytes=outcome.dest_bytes,
            ratio=_ratio(src_bytes, outcome.dest_bytes) if outcome.status == "converted" else "",
            status=outcome.status, error=outcome.error,
        )
        report(progress_mod.FileDone(
            index=index, total=total, source=item.source, dest=item.dest,
            status=outcome.status, error=outcome.error,
        ))

    if to_convert and active_backend == "gpu":
        # The helper parallelises internally across the GPU, so --jobs does
        # not apply here; the whole batch goes in one invocation to amortise
        # the cost of building the Metal context.
        #
        # Results are recorded as the helper emits them rather than after the
        # batch: the helper reports in completion order, so waiting for the
        # whole invocation would leave progress silent for the entire run and
        # make cancellation impossible on the backend that is chosen by
        # default. `_record` needs the input position, which the helper's
        # output does not carry, so it is looked up per source.
        position_by_source = {item.source: position for position, item in enumerate(to_convert)}
        gpu_recorded: Set[Path] = set()
        completed = 0

        def _on_gpu_result(source: Path, outcome: convert_mod.ConvertOutcome) -> None:
            nonlocal completed
            position = position_by_source.get(source)
            if position is None:
                return  # not a file we asked for; nothing to record it against
            gpu_recorded.add(source)
            completed += 1
            _record(to_convert[position], outcome, position, completed, len(to_convert))

        def _gpu_should_cancel() -> bool:
            nonlocal cancelled
            if should_cancel is not None and should_cancel():
                cancelled = True
                return True
            return False

        results = gpu_mod.convert_batch(
            [(i.source, i.dest) for i in to_convert], quality, source_meta,
            on_result=_on_gpu_result,
            should_cancel=_gpu_should_cancel if should_cancel is not None else None,
        )

        # Outcomes that never came down the wire: files the helper failed to
        # report on, which convert_batch turns into failures so silence cannot
        # read as success. Replayed in input position order, like the sips
        # path's straggler sweep. A cancelled batch leaves its unattempted
        # files out of `results` entirely, so this adds nothing for them —
        # they were never tried and must not appear as failures.
        for position, item in enumerate(to_convert):
            if item.source in gpu_recorded or item.source not in results:
                continue
            completed += 1
            _record(item, results[item.source], position, completed, len(to_convert))
    elif to_convert:
        def _do(item: PlanItem):
            return item, convert_mod.convert_one(
                item.source, item.dest, quality, source_meta[item.source]
            )

        # Futures that were already running when cancellation was requested:
        # cancel() cannot stop them, and leaving the pool implicitly calls
        # shutdown(wait=True), so they run to completion and write their JPEG
        # regardless. They are recorded after the pool closes — anything on
        # disk must have a manifest row, cancelled run or not.
        unstoppable: Dict[concurrent.futures.Future, int] = {}
        completed = 0

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
            futures = {pool.submit(_do, item): position for position, item in enumerate(to_convert)}
            recorded: Set[concurrent.futures.Future] = set()
            for fut in concurrent.futures.as_completed(futures):
                item, outcome = fut.result()
                recorded.add(fut)
                completed += 1
                _record(item, outcome, futures[fut], completed, len(to_convert))
                if should_cancel is not None and should_cancel():
                    cancelled = True
                    for pending, position in futures.items():
                        if pending in recorded:
                            continue
                        # cancel() is False for anything already running or
                        # already finished-but-unconsumed: both write output.
                        if not pending.cancel():
                            unstoppable[pending] = position
                    break

        # The pool has shut down, so every straggler is finished by now.
        # Replayed in input position order to keep progress indices stable.
        for pending, position in sorted(unstoppable.items(), key=lambda kv: kv[1]):
            if pending.cancelled() or pending.exception() is not None:
                continue  # nothing was written, so there is nothing to record
            item, outcome = pending.result()
            completed += 1
            _record(item, outcome, position, completed, len(to_convert))

    rows.extend(conversion_rows[position] for position in sorted(conversion_rows))

    manifest_dest = manifest_path or (dst / "manifest.csv")
    write_manifest(rows, manifest_dest)

    failures = [r for r in rows if r.status == "failed"]
    report(progress_mod.Done(
        converted=sum(1 for r in rows if r.status == "converted"),
        skipped=sum(1 for r in rows if r.status == "skipped"),
        failed=len(failures),
        manifest=manifest_dest,
        cancelled=cancelled,
    ))

    return 1 if failures else 0


def _print_dry_run_summary(src, dst, raw_files, non_raw_files, to_convert, items, meta_errors):
    n_skip_exists = sum(1 for i in items if i.action == "skip_exists")
    n_collisions = sum(1 for i in items if i.action == "fail_collision")
    print("raw2jpeg: dry run (nothing written)")
    print(f"  SRC: {src}")
    print(f"  DST: {dst}")
    print(f"  RAW files found: {len(raw_files)}")
    print(f"  non-RAW files skipped: {len(non_raw_files)}")
    print(f"  would convert: {len(to_convert)}")
    print(f"  would skip (already exists): {n_skip_exists}")
    print(f"  metadata read errors: {len(meta_errors)}")
    print(f"  output name collisions: {n_collisions}")
