import hashlib
import io
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from collections import namedtuple
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from helpers import FakeEngine, hold_open, upload, wav
from test_convert import tiny_whisper
from test_diarize import archive
from test_fetch import FileServer

from transcribey import (
    diarize,
    fetch,
    install_diarizer,
    installs,
    models,
    nvidia,
    project,
    transcribe,
)
from transcribey.project import Project

FILES = {"model.bin": b"m" * 5000, "config.json": b"c", "vocabulary.txt": b"v"}
CONVERTED = sorted([*models.MODEL_FILES, "vocabulary.json"])


def fake_source(files=FILES):
    return {
        "repo": "someone/model",
        "revision": "abc",
        "files": {n: [len(d), hashlib.sha256(d).hexdigest()] for n, d in files.items()},
    }


def patch(test, *args, **kw):
    patcher = mock.patch.object(*args, **kw)
    patcher.start()
    test.addCleanup(patcher.stop)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data = self.root / "data"
        self.project = Project(self.data)
        self.job = transcribe.Job(self.project, FakeEngine)
        self.cached = set()
        self.snapshot = self.root / "snapshot"
        patch(
            self,
            models,
            "cached_dir",
            lambda source: self.snapshot if source["repo"] in self.cached else None,
        )
        sizes = sum(map(len, FILES.values()))
        for name in ("small", "medium", "openthai"):
            info = {**models.MODEL_INFO[name], "source": fake_source(), "size": sizes}
            patcher = mock.patch.dict(models.MODEL_INFO, {name: info})
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = FileServer(
            self, {f"/someone/model/resolve/abc/{n}": d for n, d in FILES.items()}
        )
        self.gate = threading.Event()
        self.gate.set()
        real = fetch.download

        def local(url, dest, cancelled=None, **kw):
            while not self.gate.wait(0.01):
                if cancelled and cancelled():
                    raise fetch.Cancelled()
            url = url.replace("https://huggingface.co", self.server.url)
            real(url, dest, cancelled=cancelled, **kw)

        patch(self, fetch, "download", local)
        self.installs = installs.Installs(self.data, self.job)
        self.addCleanup(self.installs.close)

    def folder(self, name="small"):
        return self.data / "models" / name

    def write(self, name="small", files=FILES):
        self.folder(name).mkdir(parents=True, exist_ok=True)
        for file, content in files.items():
            (self.folder(name) / file).write_bytes(content)

    def wait(self, name="small", phases=("done", "error", "cancelled")):
        end = time.time() + 10
        while time.time() < end:
            item = self.installs.status()[name]
            if item["phase"] in phases:
                return item
            time.sleep(0.01)
        self.fail(f"{name} stayed {item}")

    def entries(self):
        return sorted(p.name for p in (self.data / "models").iterdir())


class InstallTest(Base):
    def test_a_download_is_installed_in_place_of_an_incomplete_folder(self):
        self.write(files={"config.json": b"earlier"})
        self.assertEqual(models.model_state(self.data, "small"), "incomplete")
        self.assertIsNone(self.installs.add("small"))
        item = self.wait()
        total = sum(map(len, FILES.values()))
        self.assertEqual(item, {"phase": "done", "got": total, "total": total, "error": None})
        self.assertEqual(self.entries(), ["small"])
        self.assertEqual({p.name: p.read_bytes() for p in self.folder().iterdir()}, FILES)
        self.assertEqual(models.model_state(self.data, "small"), "installed")
        self.assertEqual(self.installs.add("small"), "Already installed")

    def test_a_file_that_fails_its_checksum_installs_nothing(self):
        self.server.files["/someone/model/resolve/abc/vocabulary.txt"] = b"x"
        self.write(files={"config.json": b"earlier"})
        self.installs.add("small")
        item = self.wait()
        self.assertEqual(item["phase"], "error")
        self.assertIn("checksum", item["error"])
        self.assertEqual(self.entries(), ["small"])
        self.assertEqual(os.listdir(self.folder()), ["config.json"])
        self.assertEqual((self.folder() / "config.json").read_bytes(), b"earlier")

    def test_a_stopped_download_leaves_nothing_and_can_be_tried_again(self):
        self.gate.clear()
        self.installs.add("small")
        self.wait(phases=("downloading",))
        self.assertEqual(self.installs.add("small"), "Already downloading")
        self.assertIsNone(self.installs.cancel("small"))
        self.assertEqual(self.wait()["phase"], "cancelled")
        self.assertEqual(self.entries(), [])
        self.gate.set()
        self.assertIsNone(self.installs.add("small"))
        self.assertEqual(self.wait()["phase"], "done")

    def test_one_at_a_time_and_a_waiting_one_can_be_stopped(self):
        self.gate.clear()
        for name in ("small", "medium", "openthai"):
            self.assertIsNone(self.installs.add(name))
        self.wait(phases=("downloading",))
        self.assertEqual(self.installs.status()["medium"]["phase"], "waiting")
        self.installs.cancel("medium")
        self.assertEqual(self.installs.status()["medium"]["phase"], "cancelled")
        self.gate.set()
        self.assertEqual(self.wait("openthai")["phase"], "done")
        self.assertEqual(self.entries(), ["openthai", "small"])

    def test_no_room_on_the_disk_says_how_much_is_needed(self):
        usage = namedtuple("usage", "total used free")(1, 1, 100_000_000)
        with mock.patch.object(shutil, "disk_usage", return_value=usage):
            self.installs.add("small")
            item = self.wait()
        self.assertEqual(item["phase"], "error")
        self.assertIn("needs 0.2 GB, and 0.1 GB is free", item["error"])
        self.assertEqual(self.entries(), [])

    def test_refused_names(self):
        for name in ("nope", "../small"):
            self.assertEqual(self.installs.add(name), "Unknown model")
            self.assertEqual(self.installs.cancel(name), "Unknown model")
            self.assertEqual(self.installs.remove(name), "Unknown model")
        self.assertEqual(self.installs.remove("small"), "This model cannot be deleted")
        self.assertEqual(self.installs.status(), {})

    def test_only_leftovers_nobody_writes_to_are_removed_at_startup(self):
        for name in (".part-old", ".part-fresh"):
            self.write(f"{name}/new")
        stale = self.data / ".part-diarizer-x"
        stale.mkdir()
        then = time.time() - installs.STALE - 60
        for path in (stale, self.folder(".part-old"), *self.folder(".part-old").rglob("*")):
            os.utime(path, (then, then))
        # an old folder with a file that is still being written
        os.utime(self.folder(".part-fresh"), (then, then))
        installs.Installs(self.data, self.job)
        self.assertEqual(self.entries(), [".part-fresh"])
        self.assertFalse(stale.exists())

    def test_two_copies_on_one_folder_do_not_mix_their_files(self):
        self.gate.clear()
        self.installs.add("small")
        self.wait(phases=("downloading",))
        other = installs.Installs(self.data, self.job)
        self.addCleanup(other.close)
        other.add("small")
        end = time.time() + 10
        while len(list(self.data.glob("models/.part-*"))) < 2 and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(len(self.entries()), 2)
        self.gate.set()
        self.wait()
        while other.status()["small"]["phase"] in installs.ACTIVE and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(self.entries(), ["small"])
        self.assertEqual({p.name: p.read_bytes() for p in self.folder().iterdir()}, FILES)

    def test_closing_stops_the_download_and_the_line(self):
        self.gate.clear()
        self.installs.add("small")
        self.installs.add("medium")
        self.wait(phases=("downloading",))
        self.installs.close()
        self.assertEqual(
            [i["phase"] for i in self.installs.status().values()], ["cancelled", "cancelled"]
        )
        self.assertEqual(self.entries(), [])


class ConvertTest(Base):
    def setUp(self):
        super().setUp()
        source = self.root / "source"
        tiny_whisper(source)
        files = {p.name: p.read_bytes() for p in source.iterdir()}
        self.total = sum(map(len, files.values()))
        info = {**models.MODEL_INFO["typhoon"], "source": fake_source(files), "size": 1000}
        patcher = mock.patch.dict(models.MODEL_INFO, {"typhoon": info})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server.files.update({f"/someone/model/resolve/abc/{n}": d for n, d in files.items()})

    def child(self, code):
        real = diarize.run
        patch(
            self,
            diarize,
            "run",
            lambda args, *rest: real([sys.executable, "-c", code], *rest),
        )

    def test_a_download_is_converted_and_installed(self):
        self.assertIsNone(self.installs.add("typhoon"))
        item = self.wait("typhoon")
        self.assertEqual(
            item, {"phase": "done", "got": self.total, "total": self.total, "error": None}
        )
        self.assertEqual(self.entries(), ["typhoon"])
        self.assertEqual(sorted(p.name for p in self.folder("typhoon").iterdir()), CONVERTED)
        self.assertEqual(models.model_state(self.data, "typhoon"), "installed")

    def test_the_working_directory_of_the_app_does_not_reach_the_converter(self):
        (self.root / "numpy.py").write_text("raise ImportError('stray')", "utf-8")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        src = Path(installs.__file__).resolve().parents[1]
        env = mock.patch.dict(os.environ, {"PYTHONPATH": str(src)})
        env.start()
        self.addCleanup(env.stop)
        self.installs = installs.Installs("data", self.job)
        self.addCleanup(self.installs.close)
        self.installs.add("typhoon")
        item = self.wait("typhoon")
        self.assertEqual((item["phase"], item["error"]), ("done", None))
        self.assertEqual(models.model_state(self.data, "typhoon"), "installed")

    def test_the_packaged_app_converts_with_its_own_program(self):
        seen = []
        patch(self, sys, "frozen", True, create=True)
        patch(self, diarize, "run", lambda args, *_: seen.append(args) or "")
        self.installs._convert({"stop": threading.Event()}, self.root / "src", self.root / "dst")
        self.assertEqual(
            seen, [[sys.executable, "--convert", str(self.root / "src"), str(self.root / "dst")]]
        )

    def test_stop_while_converting_leaves_nothing(self):
        self.child("import time; time.sleep(60)")
        self.installs.add("typhoon")
        self.wait("typhoon", ("converting",))
        self.assertEqual(self.installs.add("typhoon"), "Already downloading")
        self.installs.cancel("typhoon")
        self.assertEqual(self.wait("typhoon")["phase"], "cancelled")
        self.assertEqual(self.entries(), [])

    def test_a_failed_conversion_says_why_and_keeps_the_earlier_folder(self):
        self.child("raise SystemExit('MemoryError')")
        self.write("typhoon", {"config.json": b"earlier"})
        self.installs.add("typhoon")
        item = self.wait("typhoon")
        self.assertEqual(
            (item["phase"], item["error"]),
            (
                "error",
                "The model could not be converted. This needs about 4 GB of free memory, "
                "so close other programs and try again. "
                "Details: converting failed (exit code 1): MemoryError",
            ),
        )
        self.assertEqual(self.entries(), ["typhoon"])
        self.assertEqual((self.folder("typhoon") / "config.json").read_bytes(), b"earlier")

    def test_the_disk_needs_room_for_the_download_and_the_converted_model(self):
        usage = namedtuple("usage", "total used free")(1, 1, self.total + installs.SPARE)
        with mock.patch.object(shutil, "disk_usage", return_value=usage):
            self.installs.add("typhoon")
            item = self.wait("typhoon")
        self.assertIn("Not enough free disk space", item["error"])


class RemoveTest(Base):
    def setUp(self):
        super().setUp()
        upload(self.project, "a.wav", wav())
        self.rid = self.project.state()["recordings"][0]["id"]

    def run_job(self, model):
        got = self.job.start({"recordings": [self.rid], "model": model})
        self.job.wait(10)
        return got

    def test_an_installed_or_incomplete_model_is_deleted(self):
        for files in (FILES, {"config.json": b"c"}):
            self.write(files=files)
            self.assertIsNone(self.installs.remove("small"))
            self.assertEqual(self.entries(), [])

    def test_an_idle_model_is_deleted_and_can_be_downloaded_and_run_again(self):
        self.write()
        self.run_job("small")
        self.assertIsNone(self.installs.remove("small"))
        self.assertIsNone(self.job._engine)
        self.assertIn("is not downloaded", self.run_job("small")["error"])
        self.assertIsNone(self.installs.add("small"))
        self.wait()
        self.assertEqual(self.run_job("small"), {"ok": True})

    def test_the_last_model_leaves_none_after_a_restart(self):
        self.write()
        self.assertIsNone(self.installs.remove("small"))
        catalog = models.model_catalog(Project(self.data).dir)
        self.assertEqual({m["state"] for m in catalog}, {"missing"})
        self.assertFalse(any(m["removable"] for m in catalog))

    def test_a_model_is_deleted_while_another_downloads(self):
        self.write("medium")
        self.gate.clear()
        self.installs.add("small")
        self.wait(phases=("downloading",))
        self.assertIsNone(self.installs.remove("medium"))
        self.gate.set()
        self.assertEqual(self.wait()["phase"], "done")
        self.assertEqual(self.entries(), ["small"])

    def test_a_cached_model_is_installed_and_cannot_be_deleted(self):
        self.cached.add("someone/model")
        entry = next(m for m in models.model_catalog(self.data) if m["name"] == "small")
        self.assertEqual((entry["state"], entry["removable"]), ("installed", False))
        self.assertEqual(self.installs.add("small"), "Already installed")
        self.assertEqual(self.installs.remove("small"), "This model cannot be deleted")

    def test_a_general_model_runs_from_its_folder_else_from_the_cache(self):
        loaded = []

        class Recording(FakeEngine):
            def __init__(self, model_name, *a):
                loaded.append(model_name)
                super().__init__(model_name, *a)

        self.job.engine_cls = Recording
        self.cached.add("someone/model")
        self.run_job("small")
        self.write()
        self.run_job("small")
        self.run_job("some/custom-model")
        self.assertEqual(loaded, [str(self.snapshot), str(self.folder()), "some/custom-model"])

    def test_a_run_on_the_cached_copy_does_not_keep_the_folder(self):
        self.write(files={"config.json": b"c"})
        self.cached.add("someone/model")
        go = threading.Event()

        class Waiting(FakeEngine):
            def transcribe(self, *a, **kw):
                go.wait(10)
                return super().transcribe(*a, **kw)

        self.job.engine_cls = Waiting
        self.job.start({"recordings": [self.rid], "model": "small"})
        self.assertIsNone(self.installs.remove("small"))
        self.assertTrue(self.job.running)
        go.set()
        self.job.wait(10)

    def test_a_run_never_downloads_a_model_by_itself(self):
        for model, title in (("small", "Whisper Small"), ("openthai", "OpenThai 2.1")):
            for extra in ({}, {"check": True}, {"start": 0, "end": 1}):
                got = self.job.start({"recordings": [self.rid], "model": model, **extra})
                self.assertEqual(
                    got["error"],
                    f"{title} is not downloaded. "
                    "Choose or download a speech model in step 2 first.",
                )

    def test_a_model_being_loaded_stays(self):
        self.write()
        loading, go = threading.Event(), threading.Event()

        class Slow(FakeEngine):
            def __init__(self, *a):
                loading.set()
                go.wait(10)
                super().__init__(*a)

        self.job.engine_cls = Slow
        self.job.start({"recordings": [self.rid], "model": "small"})
        self.assertTrue(loading.wait(10))
        self.assertEqual(self.installs.remove("small"), "Stop the transcription first")
        go.set()
        self.job.wait(10)

    def test_the_model_of_a_running_job_stays(self):
        self.write()
        self.write("medium")
        go = threading.Event()

        class Waiting(FakeEngine):
            def transcribe(self, *a, **kw):
                go.wait(10)
                return super().transcribe(*a, **kw)

        self.job.engine_cls = Waiting
        self.job.start({"recordings": [self.rid], "model": "small"})
        self.assertEqual(self.installs.remove("small"), "Stop the transcription first")
        self.assertIsNone(self.installs.remove("medium"))
        go.set()
        self.job.wait(10)
        self.assertIsNotNone(self.job._engine)
        self.assertIsNone(self.installs.remove("small"))
        self.assertIsNone(self.job._engine)

    def test_a_run_cannot_start_while_its_model_is_being_deleted(self):
        self.write("openthai")
        got = []
        starting = threading.Thread(target=lambda: got.append(self.run_job("openthai")))

        def change():
            starting.start()
            starting.join(0.1)
            self.assertEqual(got, [])
            shutil.rmtree(self.folder("openthai"))

        self.assertTrue(self.job.unless_using(self.folder("openthai"), change))
        starting.join(10)
        self.assertIn("is not downloaded", got[0]["error"])

    @unittest.skipUnless(os.name == "nt", "needs a Windows junction")
    def test_a_junction_is_deleted_twice_and_never_followed(self):
        import _winapi

        outside = self.root / "outside"
        outside.mkdir()
        (outside / "model.bin").write_bytes(b"keep")
        (self.data / "models").mkdir()
        for _ in range(2):
            _winapi.CreateJunction(str(outside), str(self.folder()))
            self.assertIsNone(self.installs.remove("small"))
            self.assertEqual(self.entries(), [])
            self.assertEqual((outside / "model.bin").read_bytes(), b"keep")

    @unittest.skipUnless(os.name == "posix", "needs a symlink")
    def test_a_link_is_deleted_and_not_followed(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "model.bin").write_bytes(b"keep")
        (self.data / "models").mkdir()
        self.folder().symlink_to(outside)
        self.assertIsNone(self.installs.remove("small"))
        self.assertEqual(self.entries(), [])
        self.assertEqual((outside / "model.bin").read_bytes(), b"keep")

    @unittest.skipUnless(os.name == "posix", "needs a symlink")
    def test_nothing_is_deleted_through_a_linked_models_folder(self):
        outside = self.root / "outside"
        (outside / "small").mkdir(parents=True)
        (self.data / "models").symlink_to(outside)
        self.assertEqual(self.installs.remove("small"), "This model cannot be deleted")
        self.assertTrue((outside / "small").is_dir())


class NvidiaBesideProjectTest(Base):
    def setUp(self):
        super().setUp()
        dlls = {"cublas64_12.dll": b"b" * 30, "cublasLt64_12.dll": b"l" * 40}
        patch(self, nvidia, "FILES", {n: (f"pkg/{n}", len(d)) for n, d in dlls.items()})
        patch(self, project, "DELETE_WAIT", 0.2)
        nvidia.folder(self.data).mkdir()
        for name, content in dlls.items():
            (nvidia.folder(self.data) / name).write_bytes(content)
        upload(self.project, "a.wav", wav())
        self.audio = next((self.data / "audio").iterdir())
        self.later = self.data / "delete-later.json"

    def start_over_with_the_audio_held(self):
        with hold_open({self.audio.name}):
            self.project.reset()
        self.assertTrue(self.later.exists())

    def test_start_over_keeps_the_nvidia_files_and_an_installed_model(self):
        self.write()
        self.assertIsNone(self.project.reset())
        self.assertEqual(self.project.state()["recordings"], [])
        self.assertTrue(nvidia.installed(self.data))
        self.assertEqual(models.model_state(self.data, "small"), "installed")

    def test_deleting_the_nvidia_files_leaves_a_waiting_audio_copy(self):
        self.start_over_with_the_audio_held()
        noted = self.later.read_bytes()
        self.assertIsNone(self.installs.remove("nvidia"))
        self.assertFalse(nvidia.folder(self.data).exists())
        self.assertEqual(self.audio.read_bytes(), wav())
        self.assertEqual(self.later.read_bytes(), noted)

    def test_the_next_start_deletes_a_waiting_audio_copy_and_keeps_the_nvidia_files(self):
        self.start_over_with_the_audio_held()
        Project(self.data)
        self.assertFalse(self.audio.exists())
        self.assertFalse(self.later.exists())
        self.assertTrue(nvidia.installed(self.data))


@unittest.skipUnless(diarize.platform_name(), "needs a sherpa-onnx build")
class DiarizerTest(Base):
    def setUp(self):
        super().setUp()
        exe = diarize.tool_path(self.data).name
        lib = "bin/x.dll" if os.name == "nt" else "lib/libonnxruntime.so"
        tool = archive(self.root / "tool", {f"p/bin/{exe}": b"tool", f"p/{lib}": b"l"})
        model = archive(self.root / "model", {"m/nemotron-3-diarization.onnx": b"model"})
        self.failure = None

        def download(url, dest, on_progress=None, cancelled=None, **_):
            if self.failure:
                raise self.failure
            data = (tool if "nightly" in url else model).read_bytes()
            Path(dest).write_bytes(data)
            on_progress(len(data), len(data))
            while not self.gate.wait(0.01):
                if cancelled():
                    raise fetch.Cancelled()

        patch(self, fetch, "download", download)
        out = redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def test_a_failed_install_says_why_and_can_be_tried_again(self):
        self.failure = OSError("could not connect: no network")
        self.installs.add("diarizer")
        item = self.wait("diarizer")
        self.assertEqual((item["phase"], item["error"]), ("error", "Could not connect: no network"))
        self.failure = None
        self.assertIsNone(self.installs.add("diarizer"))
        self.assertEqual(self.wait("diarizer")["phase"], "done")
        self.assertEqual(diarize.diarizer_state(self.data), "installed")
        self.assertEqual(self.installs.add("diarizer"), "Already installed")
        self.assertIsNone(self.job._diarizer_error([]))

    def test_a_stopped_install_leaves_nothing(self):
        self.gate.clear()
        self.installs.add("diarizer")
        self.wait("diarizer", ("downloading",))
        self.installs.cancel("diarizer")
        self.assertEqual(self.wait("diarizer")["phase"], "cancelled")
        self.assertEqual([p.name for p in self.data.iterdir() if p.name != "transcribey.lock"], [])

    def slow_unpacking(self):
        """An archive that takes seconds to unpack once it has arrived."""
        archive(self.root / "model", {"m/nemotron-3-diarization.onnx": os.urandom(200_000)})
        real = install_diarizer._Arriving.readinto

        def slow(source, buffer):
            time.sleep(0.05)
            return real(source, memoryview(buffer)[:2000])

        patch(self, install_diarizer._Arriving, "readinto", slow)

    def test_unpacking_reports_how_far_it_is(self):
        self.slow_unpacking()
        self.installs.add("diarizer")
        first = self.wait("diarizer", ("unpacking",))
        end = time.time() + 10
        while (now := self.installs.status()["diarizer"])["got"] == first["got"]:
            self.assertLess(time.time(), end)
            time.sleep(0.02)
        self.assertEqual(now["phase"], "unpacking")
        self.assertLess(first["got"], now["got"])
        self.assertLess(now["got"], now["total"])

    def test_stop_while_unpacking_leaves_nothing(self):
        self.slow_unpacking()
        self.installs.add("diarizer")
        self.wait("diarizer", ("unpacking",))
        start = time.time()
        self.installs.cancel("diarizer")
        self.assertEqual(self.wait("diarizer")["phase"], "cancelled")
        self.assertLess(time.time() - start, 2)
        self.assertEqual([p.name for p in self.data.iterdir() if p.name != "transcribey.lock"], [])

    def install(self):
        self.installs.add("diarizer")
        self.assertEqual(self.wait("diarizer")["phase"], "done")

    def split_run(self, split):
        upload(self.project, "a.wav", wav())
        rid = self.project.state()["recordings"][0]["id"]
        self.project.update_recording(rid, split=split)
        self.write()
        go = threading.Event()
        self.addCleanup(go.set)

        class Waiting(FakeEngine):
            def transcribe(self, *a, **kw):
                go.wait(10)
                return super().transcribe(*a, **kw)

        self.job.engine_cls = Waiting
        patch(self, diarize, "turns", lambda *a: go.wait(10) and [])
        self.assertEqual(self.job.start({"recordings": [rid], "model": "small"}), {"ok": True})
        return go

    def test_it_is_deleted_and_can_be_downloaded_again(self):
        self.install()
        self.assertTrue(diarize.removable(self.data))
        self.assertIsNone(self.installs.remove("diarizer"))
        self.assertFalse(diarize.diarizer_dir(self.data).exists())
        self.assertEqual(diarize.diarizer_state(self.data), "missing")
        self.assertEqual(list(self.data.glob(".part-*")), [])
        self.assertEqual(self.installs.status(), {})
        self.assertEqual(self.installs.remove("diarizer"), "Speaker splitting cannot be deleted")
        self.install()
        self.assertEqual(diarize.diarizer_state(self.data), "installed")

    def test_its_size_leaves_out_the_audio_of_a_run(self):
        self.install()
        size = diarize.disk_size(self.data)
        audio = diarize.diarizer_dir(self.data) / f"{project.SPLIT_PREFIX}x.wav"
        audio.write_bytes(b"a" * 1000)
        self.assertEqual(diarize.disk_size(self.data), size)

    def test_it_stays_while_a_run_splits_speakers(self):
        self.install()
        go = self.split_run(True)
        self.assertEqual(self.installs.remove("diarizer"), "Stop the transcription first")
        self.assertEqual(diarize.diarizer_state(self.data), "installed")
        go.set()
        self.job.wait(10)
        self.assertIsNone(self.installs.remove("diarizer"))

    def test_a_run_that_splits_nothing_does_not_keep_it(self):
        self.install()
        self.split_run(False)
        self.assertIsNone(self.installs.remove("diarizer"))

    def test_it_stays_while_it_downloads(self):
        self.gate.clear()
        self.installs.add("diarizer")
        self.wait("diarizer", ("downloading",))
        self.assertEqual(self.installs.remove("diarizer"), "Stop the download first")

    def test_an_open_file_keeps_all_of_it(self):
        self.install()
        with mock.patch.object(Path, "rename", side_effect=PermissionError("in use")):
            error = self.installs.remove("diarizer")
        self.assertIn("Close Transcribey and try again", error)
        self.assertEqual(diarize.diarizer_state(self.data), "installed")

    @unittest.skipUnless(os.name == "posix", "needs a symlink")
    def test_an_install_elsewhere_is_left_alone(self):
        self.install()
        outside = self.root / "outside"
        diarize.diarizer_dir(self.data).rename(outside)
        diarize.diarizer_dir(self.data).symlink_to(outside)
        self.assertFalse(diarize.removable(self.data))
        self.assertEqual(self.installs.remove("diarizer"), "Speaker splitting cannot be deleted")
        self.assertTrue((outside / "model.onnx").is_file())

    def test_the_disk_needs_room_for_the_peak_not_only_the_download(self):
        room = diarize.SIZE + installs.SPARE
        usage = namedtuple("usage", "total used free")(1, 1, room)
        with mock.patch.object(shutil, "disk_usage", return_value=usage):
            self.installs.add("diarizer")
            item = self.wait("diarizer")
        self.assertEqual(item["phase"], "error")
        self.assertIn("Not enough free disk space: this needs 0.8 GB", item["error"])
        self.assertEqual([p.name for p in self.data.iterdir() if p.name != "transcribey.lock"], [])

    def test_a_computer_without_a_build_is_told_so(self):
        with mock.patch.object(diarize, "PLATFORMS", {}):
            self.assertIn("not available", self.installs.add("diarizer"))


class CommandLineTest(unittest.TestCase):
    def test_the_installer_prints_its_progress(self):
        def download(url, dest, on_progress, cancelled):
            for got in (1_000_000, 2_000_000):
                on_progress(got, 2_000_000)

        out = io.StringIO()
        with mock.patch.object(fetch, "download", download), redirect_stdout(out):
            install_diarizer._get("https://x", "unused", None, None)
        self.assertEqual(out.getvalue(), "Downloading https://x\n  50% of 2 MB\n  100% of 2 MB\n")


class CatalogTest(unittest.TestCase):
    def test_every_source_is_pinned(self):
        for m in models.MODELS:
            source = m["source"]
            self.assertRegex(source["revision"], r"^[0-9a-f]{40}$", m["name"])
            weights = ".safetensors" if m.get("convert") else "model.bin"
            self.assertTrue(any(f.endswith(weights) for f in source["files"]))
            for _, sha256 in source["files"].values():
                self.assertRegex(sha256, r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
