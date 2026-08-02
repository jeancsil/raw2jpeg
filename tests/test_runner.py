import csv
import io
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from raw2jpeg import convert as convert_mod
from raw2jpeg import metadata as metadata_mod
from raw2jpeg import gpu as gpu_mod
from raw2jpeg import progress, runner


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

    The conversion tests pass backend="sips" explicitly. They stub
    convert_one, which only the sips path calls, so leaving them on "auto"
    would make them pass or fail depending on whether the machine happened
    to have run `make build`.
    """

    def _stub_metadata(self, path):
        return metadata_mod.ImageMetadata(
            capture_date=datetime(2025, 7, 11, 9, 33, 47), width=100, height=80, orientation=None,
        )

    @patch("raw2jpeg.runner.metadata_mod.get_metadata")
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

    @patch("raw2jpeg.runner.metadata_mod.get_metadata")
    @patch("raw2jpeg.runner.convert_mod.convert_one")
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
                manifest_path=None, quiet=True, verbose=False, backend="sips",
            )

            self.assertEqual(exit_code, 0)
            manifest_path = dst / "manifest.csv"
            self.assertTrue(manifest_path.exists())
            with manifest_path.open(newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["status"], "converted")
            self.assertEqual(rows[0]["dest"], str(dst / "2025-07-11_IMG_0001.jpg"))

    @patch("raw2jpeg.runner.metadata_mod.get_metadata")
    def test_non_raw_files_are_skipped_with_manifest_note(self, mock_get_metadata):
        mock_get_metadata.side_effect = self._stub_metadata
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            dst = Path(tmp) / "dst"
            (src / "readme.txt").write_bytes(b"hi")

            exit_code = runner.run(
                src=src, dst=dst, quality=85, jobs=1, force=False, dry_run=False,
                manifest_path=None, quiet=True, verbose=False, backend="sips",
            )

            self.assertEqual(exit_code, 0)
            with (dst / "manifest.csv").open(newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(rows[0]["status"], "skipped")
            self.assertEqual(rows[0]["error"], "not a RAW file")


class SelectBackendTest(unittest.TestCase):
    """Backend choice must be predictable and never silently downgrade."""

    @patch("raw2jpeg.runner.gpu_mod.is_available", return_value=False)
    def test_explicit_sips_does_not_probe_for_a_gpu(self, mock_available):
        backend, note = runner.select_backend("sips")
        self.assertEqual(backend, "sips")
        self.assertEqual(note, "")
        mock_available.assert_not_called()

    @patch("raw2jpeg.runner.gpu_mod.is_available", return_value=True)
    def test_auto_prefers_gpu_when_available(self, _):
        backend, note = runner.select_backend("auto")
        self.assertEqual(backend, "gpu")
        self.assertIn("gpu", note)

    @patch("raw2jpeg.runner.gpu_mod.is_available", return_value=False)
    def test_auto_falls_back_to_sips_and_says_so(self, _):
        backend, note = runner.select_backend("auto")
        self.assertEqual(backend, "sips")
        # The fallback must be visible: a silent downgrade to the slow path
        # is indistinguishable from the GPU build having made no difference.
        self.assertIn("make build", note)

    @patch("raw2jpeg.runner.gpu_mod.is_available", return_value=False)
    def test_explicit_gpu_fails_loudly_rather_than_falling_back(self, _):
        # Asking for gpu and silently getting sips would misreport what ran.
        with self.assertRaises(FileNotFoundError) as ctx:
            runner.select_backend("gpu")
        self.assertIn("make build", str(ctx.exception))


class FakeHelperProc:
    """Stands in for the helper process now that it is driven with Popen.

    stdout is consumed by line iteration rather than read in one go, so it
    has to behave like a file object, not a string. stderr is None, matching
    a real Popen given a file object rather than a pipe for stderr — the
    helper writes there directly and the driver reads the file afterwards.
    """

    def __init__(self, stdout="", returncode=0, pid=4242):
        self.stdout = io.StringIO(stdout)
        self.stderr = None
        self.stdin = io.StringIO()
        self.returncode = returncode
        self.pid = pid
        self.terminated = False

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.terminated = True


class GpuBatchTest(unittest.TestCase):
    """The GPU driver parses helper output; unaccounted files must not pass."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = Path(self.tmp.name) / "IMG_0001.CR2"
        self.src.write_bytes(b"raw")
        self.dest = Path(self.tmp.name) / "out.jpg"
        self.meta = {self.src: metadata_mod.ImageMetadata(
            capture_date=datetime(2025, 7, 11, 9, 33, 47), width=5184, height=3456, orientation=None,
        )}
        self.helper = Path("/fake/raw2jpeg-gpu")

    def _run_with(self, stdout, returncode=0, stderr=""):
        proc = FakeHelperProc(stdout=stdout, returncode=returncode)

        def fake_popen(*args, **kwargs):
            # The real helper writes into whatever stderr it is handed, which
            # is now a temp file rather than a pipe. Writing it here keeps the
            # mock honest about where the driver reads stderr from.
            sink = kwargs.get("stderr")
            if stderr and sink is not None:
                sink.write(stderr)
            return proc

        with patch("raw2jpeg.gpu.subprocess.Popen", side_effect=fake_popen):
            return gpu_mod.convert_batch(
                [(self.src, self.dest)], 85, self.meta, helper=self.helper,
            )

    def test_ok_line_is_parsed_into_a_converted_outcome(self):
        out = self._run_with(f"OK\t{self.dest}\t2048\t5184\t3456\t2025:07:11 09:33:47\n")
        self.assertEqual(out[self.src].status, "converted")
        self.assertEqual(out[self.src].dest_bytes, 2048)

    def test_fail_line_is_parsed_with_its_reason(self):
        out = self._run_with(f"FAIL\t{self.src}\tRAW decode failed\n")
        self.assertEqual(out[self.src].status, "failed")
        self.assertIn("RAW decode failed", out[self.src].error)

    def test_file_the_helper_never_reported_is_a_failure_not_a_success(self):
        # A crashed helper produces no line for the files it never reached.
        # Treating that silence as success is the one outcome this tool must
        # never produce, since the originals may be deleted afterwards.
        out = self._run_with("", returncode=1, stderr="helper crashed\n")
        self.assertEqual(out[self.src].status, "failed")
        self.assertIn("helper crashed", out[self.src].error)

    def test_source_without_known_dimensions_is_not_sent_for_conversion(self):
        meta = {self.src: metadata_mod.ImageMetadata(
            capture_date=None, width=None, height=None, orientation=None,
        )}
        with patch("raw2jpeg.gpu.subprocess.Popen") as mock_popen:
            out = gpu_mod.convert_batch([(self.src, self.dest)], 85, meta, helper=self.helper)
        mock_popen.assert_not_called()
        self.assertEqual(out[self.src].status, "failed")
        self.assertIn("cannot verify", out[self.src].error)

    def test_relative_paths_still_match_the_helpers_absolute_output(self):
        """Swift's URL(fileURLWithPath:) echoes paths back absolute.

        Passing relative paths and matching on the raw strings made every
        file report "no result" even though all of them had converted
        correctly — the manifest disagreed with the disk. The earlier tests
        missed it because they all used absolute paths.
        """
        import os

        cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, cwd)

        rel_src, rel_dest = Path("IMG_0001.CR2"), Path("out.jpg")
        meta = {rel_src: self.meta[self.src]}
        stdout = f"OK\t{Path(self.tmp.name).resolve() / 'out.jpg'}\t2048\t5184\t3456\t2025:07:11 09:33:47\n"
        proc = FakeHelperProc(stdout=stdout)

        with patch("raw2jpeg.gpu.subprocess.Popen", return_value=proc):
            out = gpu_mod.convert_batch([(rel_src, rel_dest)], 85, meta, helper=self.helper)

        self.assertEqual(out[rel_src].status, "converted")

    def test_fail_line_maps_back_to_the_callers_path_object(self):
        # Same normalisation issue on the failure branch: without it the
        # real reason is replaced by the generic "no result" message.
        import os

        cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, cwd)

        rel_src, rel_dest = Path("IMG_0001.CR2"), Path("out.jpg")
        meta = {rel_src: self.meta[self.src]}
        abs_src = Path(self.tmp.name).resolve() / "IMG_0001.CR2"
        proc = FakeHelperProc(stdout=f"FAIL\t{abs_src}\tRAW decode failed\n")

        with patch("raw2jpeg.gpu.subprocess.Popen", return_value=proc):
            out = gpu_mod.convert_batch([(rel_src, rel_dest)], 85, meta, helper=self.helper)

        self.assertEqual(out[rel_src].status, "failed")
        self.assertIn("RAW decode failed", out[rel_src].error)

    def test_empty_batch_does_not_spawn_the_helper(self):
        with patch("raw2jpeg.gpu.subprocess.Popen") as mock_popen:
            self.assertEqual(gpu_mod.convert_batch([], 85, {}, helper=self.helper), {})
        mock_popen.assert_not_called()


def _fake_meta(capture_date=None):
    return metadata_mod.ImageMetadata(
        capture_date=capture_date, width=100, height=50, orientation=1,
    )


class ProgressCallbackTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        root = Path(self._tmp.name)
        self.src = root / "src"
        self.dst = root / "dst"
        self.src.mkdir()
        for name in ("IMG_0001.CR2", "IMG_0002.CR2"):
            (self.src / name).write_bytes(b"raw")
        self.addCleanup(self._tmp.cleanup)

    def _run(self, events=None, should_cancel=None, only=None, progress_cb=...):
        if progress_cb is ...:
            progress_cb = (events.append if events is not None else None)
        with mock.patch.object(metadata_mod, "get_metadata", return_value=_fake_meta()), \
             mock.patch.object(
                 convert_mod, "convert_one",
                 return_value=convert_mod.ConvertOutcome(status="converted", dest_bytes=10),
             ):
            return runner.run(
                src=self.src, dst=self.dst, quality=85, jobs=2, backend="sips",
                force=False, dry_run=False, manifest_path=None,
                quiet=True, verbose=False,
                progress=progress_cb, should_cancel=should_cancel, only=only,
            )

    def test_done_event_is_last_and_counts_conversions(self):
        events = []
        self._run(events)
        self.assertIsInstance(events[-1], progress.Done)
        self.assertEqual(events[-1].converted, 2)
        self.assertFalse(events[-1].cancelled)

    def test_emits_one_file_done_per_conversion(self):
        events = []
        self._run(events)
        done = [e for e in events if isinstance(e, progress.FileDone)]
        self.assertEqual(len(done), 2)
        self.assertEqual({e.total for e in done}, {2})

    def test_only_filter_restricts_to_one_file(self):
        events = []
        self._run(events, only={self.src / "IMG_0001.CR2"})
        done = [e for e in events if isinstance(e, progress.FileDone)]
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0].source.name, "IMG_0001.CR2")

    def test_progress_none_still_prints_to_stdout(self):
        """The CLI path must be untouched when no callback is supplied."""
        buf = io.StringIO()
        with redirect_stdout(buf):
            with mock.patch.object(metadata_mod, "get_metadata", return_value=_fake_meta()), \
                 mock.patch.object(
                     convert_mod, "convert_one",
                     return_value=convert_mod.ConvertOutcome(status="converted", dest_bytes=10),
                 ):
                runner.run(
                    src=self.src, dst=self.dst, quality=85, jobs=2, backend="sips",
                    force=False, dry_run=False, manifest_path=None,
                    quiet=False, verbose=False,
                )
        self.assertIn("done: 2 converted", buf.getvalue())

    def test_cancellation_stops_early_and_still_writes_manifest(self):
        events = []
        self._run(events, should_cancel=lambda: True)
        self.assertTrue(events[-1].cancelled)
        manifest = self.dst / "manifest.csv"
        self.assertTrue(manifest.exists())
        with manifest.open() as fh:
            self.assertGreaterEqual(len(list(csv.DictReader(fh))), 1)


class ManifestOrderingTests(unittest.TestCase):
    """Conversion rows must land in input order, not completion order.

    Collecting results as they complete is what makes cancellation possible,
    but it means a slow first file finishes after a fast second one. Without
    an explicit re-sort the manifest would differ run to run for the same
    inputs, which quietly breaks diffing two runs against each other.
    """

    def test_rows_follow_input_order_when_conversions_finish_out_of_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            dst = Path(tmp) / "dst"
            src.mkdir()
            names = [f"IMG_{i:04d}.CR2" for i in range(6)]
            for name in names:
                (src / name).write_bytes(b"raw")

            # Completion order is forced with explicit gates rather than
            # staggered sleeps: on a loaded/shared runner, scheduling jitter
            # can exceed a fixed delay margin and silently reorder threads
            # (observed on GitHub Actions macos runners). Each worker blocks
            # until its gate is released, and the controller releases gates
            # one at a time — in the desired finish order — only after
            # observing the previous FileDone event, so the finish order is
            # exact regardless of thread-scheduling timing.
            finish_order = list(reversed(names))
            entered = {name: threading.Event() for name in names}
            gates = {name: threading.Event() for name in names}
            done = {name: threading.Event() for name in names}

            def slow_convert(source, dest, quality, source_meta):
                entered[source.name].set()
                gates[source.name].wait(timeout=5)
                return convert_mod.ConvertOutcome(status="converted", dest_bytes=10)

            events = []

            def on_progress(event):
                events.append(event)
                if isinstance(event, progress.FileDone):
                    done[event.source.name].set()

            with mock.patch.object(metadata_mod, "get_metadata", return_value=_fake_meta()), \
                 mock.patch.object(convert_mod, "convert_one", side_effect=slow_convert):
                runner_thread = threading.Thread(target=lambda: runner.run(
                    src=src, dst=dst, quality=85, jobs=6, backend="sips",
                    force=False, dry_run=False, manifest_path=None,
                    quiet=True, verbose=False, progress=on_progress,
                ))
                runner_thread.start()

                for name in names:
                    self.assertTrue(entered[name].wait(timeout=5), f"{name} never started converting")

                for name in finish_order:
                    gates[name].set()
                    self.assertTrue(done[name].wait(timeout=5), f"{name} never reported done")

                runner_thread.join(timeout=5)
                self.assertFalse(runner_thread.is_alive())

            with (dst / "manifest.csv").open(newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual([Path(r["source"]).name for r in rows], names)

            # The events, by contrast, are allowed to arrive as they finish —
            # that is what makes live progress live. Only the file order is
            # guaranteed to be reversed here; the indices must still count up.
            file_done = [e for e in events if isinstance(e, progress.FileDone)]
            self.assertEqual([e.index for e in file_done], list(range(1, len(names) + 1)))
            self.assertEqual([e.source.name for e in file_done], list(reversed(names)))


class CancellationOrphanTests(unittest.TestCase):
    """Every JPEG on disk must have a manifest row, even on a cancelled run.

    Cancelling can only stop futures that have not started yet. The ones
    already running keep going — the pool's implicit `shutdown(wait=True)`
    waits for them — so they finish writing their output after the loop has
    broken out. Those results must still be swept up, or the run leaves
    converted files on disk that the manifest never mentions.
    """

    def test_files_written_during_shutdown_still_get_manifest_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            dst = Path(tmp) / "dst"
            src.mkdir()
            names = [f"IMG_{i:04d}.CR2" for i in range(4)]
            for name in names:
                (src / name).write_bytes(b"raw")

            # The first input returns immediately, so cancellation is requested
            # while the other three are mid-flight and cannot be cancelled.
            # Each stub writes real bytes, which is what makes an unrecorded
            # conversion observable as a file with no row.
            def writing_convert(source, dest, quality, source_meta):
                if source.name != names[0]:
                    time.sleep(0.05)
                dest.write_bytes(b"jpeg-bytes")
                return convert_mod.ConvertOutcome(status="converted", dest_bytes=10)

            events = []
            with mock.patch.object(metadata_mod, "get_metadata", return_value=_fake_meta()), \
                 mock.patch.object(convert_mod, "convert_one", side_effect=writing_convert):
                runner.run(
                    src=src, dst=dst, quality=85, jobs=4, backend="sips",
                    force=False, dry_run=False, manifest_path=None,
                    quiet=True, verbose=False, progress=events.append,
                    should_cancel=lambda: True,
                )

            self.assertTrue(events[-1].cancelled)

            on_disk = sorted(p.name for p in dst.glob("*.jpg"))
            # With a single file finished the bug would be invisible.
            self.assertGreater(len(on_disk), 1)

            with (dst / "manifest.csv").open(newline="") as fh:
                rows = list(csv.DictReader(fh))
            converted = [r for r in rows if r["status"] == "converted"]
            self.assertEqual(sorted(Path(r["dest"]).name for r in converted), on_disk)

            # Ordering and progress guarantees survive the sweep: manifest rows
            # stay in input order and FileDone indices stay contiguous.
            converted_sources = [Path(r["source"]).name for r in converted]
            self.assertEqual(converted_sources, sorted(converted_sources))
            file_done = [e for e in events if isinstance(e, progress.FileDone)]
            self.assertEqual([e.index for e in file_done], list(range(1, len(file_done) + 1)))
            self.assertEqual(len(file_done), len(on_disk))


# Drains stdin like the real helper, then reports in reverse input order with a
# pause between results. Reverse order is what distinguishes streaming from a
# post-batch loop: the latter can only ever emit in input order.
GPU_REVERSING_HELPER = r"""#!/bin/sh
tmpf=$(mktemp)
cat > "$tmpf"
tail -r "$tmpf" | while IFS='	' read -r src dst w h nd; do
    [ -n "$dst" ] || continue
    sleep 0.1
    printf 'OK\t%s\t2048\n' "$dst"
done
rm -f "$tmpf"
"""

# Reports only the first job, then hangs. Cancellation must kill it.
GPU_HANGING_HELPER = r"""#!/bin/sh
tmpf=$(mktemp)
cat > "$tmpf"
head -1 "$tmpf" | while IFS='	' read -r src dst w h nd; do
    printf 'OK\t%s\t2048\n' "$dst"
done
rm -f "$tmpf"
sleep 30
"""

# Reports every job at once (writing each output so the file really exists),
# then hangs. The real helper behaves this way under concurrency: it is
# several files ahead of whatever the caller has read when it gets killed.
GPU_BURST_HELPER = r"""#!/bin/sh
tmpf=$(mktemp); outf=$(mktemp)
cat > "$tmpf"
while IFS='	' read -r src dst w h nd; do
    [ -n "$dst" ] || continue
    printf 'jpeg-bytes' > "$dst"
    printf 'OK\t%s\t2048\n' "$dst" >> "$outf"
done < "$tmpf"
# Every file is on disk and every result is in the pipe before the caller
# reads any of them, so the kill lands at a deterministic point.
cat "$outf"
rm -f "$tmpf" "$outf"
sleep 30
"""


class GpuRunnerWiringTests(unittest.TestCase):
    """The GPU branch must stream results, not collect them.

    GPU is the default backend whenever the helper is built, so a Cancel
    button and a live progress bar that only work on the sips fallback would
    be dead controls for most users.
    """

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.src = root / "src"
        self.dst = root / "dst"
        self.src.mkdir()
        self.names = [f"IMG_{i:04d}.CR2" for i in range(4)]
        for name in self.names:
            (self.src / name).write_bytes(b"raw")

    def _helper(self, body):
        path = Path(self._tmp.name) / "fake-gpu-helper"
        path.write_text(body)
        path.chmod(0o755)
        return path

    def _run(self, helper_body, events, should_cancel=None):
        helper = self._helper(helper_body)
        with mock.patch.object(metadata_mod, "get_metadata", return_value=_fake_meta()), \
             mock.patch.object(gpu_mod, "is_available", return_value=True), \
             mock.patch.object(gpu_mod, "helper_path", return_value=helper):
            return runner.run(
                src=self.src, dst=self.dst, quality=85, jobs=4, backend="gpu",
                force=False, dry_run=False, manifest_path=None,
                quiet=True, verbose=False,
                progress=events.append, should_cancel=should_cancel,
            )

    def _manifest_rows(self):
        with (self.dst / "manifest.csv").open(newline="") as fh:
            return list(csv.DictReader(fh))

    def test_file_done_events_arrive_as_the_helper_reports_them(self):
        events = []
        stamps = []

        class TimestampingEvents:
            """Only `.append` is used, which is all runner needs of a sink."""

            def append(self, event):
                stamps.append(time.monotonic())
                events.append(event)

        start = time.monotonic()
        self._run(GPU_REVERSING_HELPER, TimestampingEvents())
        elapsed = time.monotonic() - start

        file_done = [e for e in events if isinstance(e, progress.FileDone)]
        self.assertEqual(len(file_done), len(self.names))
        # Completion order, not input order: collecting the whole batch first
        # and replaying it could only ever have produced the input order.
        self.assertEqual([e.source.name for e in file_done], list(reversed(self.names)))
        self.assertEqual([e.index for e in file_done], list(range(1, len(self.names) + 1)))
        self.assertEqual({e.total for e in file_done}, {len(self.names)})

        # Delivered during the run rather than in a burst at the end: the
        # first conversion is reported well before the helper has finished.
        first_file_done_at = min(
            stamp for stamp, event in zip(stamps, events)
            if isinstance(event, progress.FileDone)
        ) - start
        self.assertGreater(elapsed, 0.3)
        self.assertLess(first_file_done_at, elapsed - 0.2)

    def test_manifest_stays_in_input_order_despite_streaming(self):
        events = []
        exit_code = self._run(GPU_REVERSING_HELPER, events)

        self.assertEqual(exit_code, 0)
        rows = self._manifest_rows()
        self.assertEqual([Path(r["source"]).name for r in rows], self.names)
        self.assertTrue(all(r["status"] == "converted" for r in rows))

    def test_cancellation_mid_batch_is_reported_and_stops_promptly(self):
        events = []
        start = time.monotonic()
        self._run(
            GPU_HANGING_HELPER, events,
            should_cancel=lambda: any(isinstance(e, progress.FileDone) for e in events),
        )
        elapsed = time.monotonic() - start

        # Without cancellation reaching convert_batch this waits out sleep 30.
        self.assertLess(elapsed, 10)
        self.assertIsInstance(events[-1], progress.Done)
        self.assertTrue(events[-1].cancelled)

    def test_cancelled_run_records_what_the_helper_reported_and_nothing_more(self):
        events = []
        self._run(
            GPU_HANGING_HELPER, events,
            should_cancel=lambda: any(isinstance(e, progress.FileDone) for e in events),
        )

        rows = self._manifest_rows()
        # Exactly the one file the helper got to. The other three were never
        # attempted; recording them as failures would fill the manifest of a
        # cancelled run with rows for work that never happened.
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "converted")
        self.assertEqual(Path(rows[0]["source"]).name, self.names[0])
        self.assertEqual(events[-1].failed, 0)

    def test_cancelled_gpu_run_leaves_no_jpeg_without_a_manifest_row(self):
        """The sips path's straggler sweep exists for this; the GPU path needs
        the same guarantee. Killing the helper cannot un-write the files it
        already finished, so every JPEG on disk must still get a row."""
        events = []
        self._run(
            GPU_BURST_HELPER, events,
            should_cancel=lambda: any(isinstance(e, progress.FileDone) for e in events),
        )

        self.assertTrue(events[-1].cancelled)
        on_disk = sorted(p.name for p in self.dst.glob("*.jpg"))
        # All of them are written before the kill, so with the results dropped
        # this is off by three rather than being invisible.
        self.assertEqual(len(on_disk), len(self.names))

        rows = self._manifest_rows()
        converted = [r for r in rows if r["status"] == "converted"]
        self.assertEqual(sorted(Path(r["dest"]).name for r in converted), on_disk)
        # Ordering and progress numbering survive the recovery: rows stay in
        # input order and no unattempted file is invented as a failure.
        row_names = [Path(r["source"]).name for r in rows]
        self.assertEqual(row_names, sorted(row_names))
        self.assertEqual([r for r in rows if r["status"] == "failed"], [])
        file_done = [e for e in events if isinstance(e, progress.FileDone)]
        self.assertEqual([e.index for e in file_done], list(range(1, len(file_done) + 1)))


if __name__ == "__main__":
    unittest.main()
