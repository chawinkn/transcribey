"""The page's own logic, in headless Chrome against a real server (tests/page.js drives it)."""

import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from helpers import FakeEngine, hold_open, seg, upload, wav
from test_diarize import archive

from transcribey import diarize, fetch, install_diarizer, models, project, server, transcribe
from transcribey.audio import BadAudio
from transcribey.project import Project
from transcribey.transcribe import Job

NODE = shutil.which("node")
CHROME = next(
    filter(None, map(shutil.which, ("google-chrome", "chromium", "chromium-browser"))), None
)


# CI has both, so there a missing one fails the test instead of skipping it
@unittest.skipUnless(os.environ.get("CI") or (NODE and CHROME), "needs Node and Chrome")
class PageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        # Chrome's child processes can still write to their profile for a moment
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def serve(self, engine_cls=FakeEngine):
        p = Project(self.tmp / "work")
        srv = server.make_server("127.0.0.1", 0, p, Job(p, engine_cls))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.installs.close)
        self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_address[1]}/"
        return p, self.url

    def drive(self, scenario, url):
        script = str(Path(__file__).with_name("page.js"))
        args = [NODE, script, CHROME, url, scenario, str(self.tmp)]
        done = subprocess.run(args, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)

    def with_lines(self):
        p, url = self.serve()
        upload(p, "a.wav", wav(3))
        p.replace_lines(p.state()["recordings"][0]["id"], [seg(0, "one"), seg(1.5, "two")])
        return p, url

    def test_edits_survive_a_failed_save(self):
        p, url = self.with_lines()
        self.drive("failedSave", url)
        lines = [(ln["text"], ln["ok"]) for ln in p.state()["lines"]]
        self.assertEqual(lines, [("one, newer", True), ("two, fixed", False)])

    def test_an_edit_made_during_a_save_wins(self):
        p, url = self.with_lines()
        self.drive("slowSave", url)
        self.assertEqual(p.state()["lines"][0]["text"], "typed during the save")

    def test_replace_all_survives_a_failed_save(self):
        p, url = self.with_lines()
        self.drive("failedReplace", url)
        self.assertEqual([ln["text"] for ln in p.state()["lines"]], ["0ne", "tw0"])

    def test_every_rejected_file_is_named(self):
        p, url = self.serve()
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("readme.txt", "no audio")
        for name, data in (("bad.zip", z.getvalue()), ("notes.txt", b"x"), ("good.wav", wav())):
            (self.tmp / name).write_bytes(data)
        self.drive("rejected", url)
        self.assertEqual([r["name"] for r in p.state()["recordings"]], ["good"])

    def test_start_over_says_what_stays_and_clears_the_labels(self):
        work = self.tmp / "work"
        (work / "audio").mkdir(parents=True)
        (work / "audio" / "s1.wav").write_bytes(wav())
        (work / "project.json").write_bytes(b"{broken")
        with redirect_stdout(io.StringIO()):
            self.with_lines()
        self.drive("startOver", self.url)
        self.assertEqual([f.name for f in (work / "audio").iterdir()], ["s1.wav"])

    def test_the_player_lets_go_of_audio_before_it_is_deleted(self):
        p, url = self.serve()
        upload(p, "a.wav", wav()), upload(p, "b.wav", wav())
        ids = [r["id"] for r in p.state()["recordings"]]
        for rid in ids:
            p.replace_lines(rid, [seg(0, "one")])
        with mock.patch.object(project, "DELETE_WAIT", 0, create=True):
            with hold_open({f"{rid}.wav" for rid in ids}):
                self.drive("release", url)

    @unittest.skipUnless(diarize.platform_name(), "needs a sherpa-onnx build")
    def test_unpacking_shows_how_far_it_is_and_can_be_stopped(self):
        exe = diarize.tool_path(self.tmp).name
        lib = "bin/x.dll" if os.name == "nt" else "lib/libonnxruntime.so"
        tool = archive(self.tmp / "tool", {f"p/bin/{exe}": b"tool", f"p/{lib}": b"l"})
        # random bytes, so the archive is big enough to take seconds at the speed below
        model = archive(self.tmp / "model", {"m/nemotron-3-diarization.onnx": os.urandom(400_000)})
        real = install_diarizer._Arriving.readinto

        def slow(source, buffer):
            time.sleep(0.05)
            return real(source, memoryview(buffer)[:2000])

        def download(url, dest, on_progress=None, **_):
            data = (tool if "nightly" in url else model).read_bytes()
            Path(dest).write_bytes(data)
            on_progress(len(data), len(data))

        p, url = self.serve()
        upload(p, "a.wav", wav())
        p.update_recording(p.state()["recordings"][0]["id"], split=True)
        out = redirect_stdout(io.StringIO())
        with (
            out,
            mock.patch.object(install_diarizer._Arriving, "readinto", slow),
            mock.patch.object(fetch, "download", download),
        ):
            self.drive("unpacking", url)
        self.assertEqual(
            sorted(f.name for f in (self.tmp / "work").iterdir()),
            ["audio", "project.json", "transcribey.lock"],
        )

    def test_the_model_in_use_can_be_deleted_down_to_the_last_one(self):
        p, url = self.serve()
        upload(p, "a.wav", wav())
        p.replace_lines(p.state()["recordings"][0]["id"], [seg(0, "kept")])
        for name in ("small", "medium"):
            folder = models.model_dir(p.dir, name)
            folder.mkdir(parents=True)
            for file in models.MODEL_INFO[name]["source"]["files"]:
                (folder / file).write_bytes(b"x")
        with (
            mock.patch.object(models, "cached_dir", lambda source: None),
            mock.patch.object(transcribe, "cuda_count", lambda: 0),
        ):
            self.drive("deleteModels", url)
        self.assertEqual(list((p.dir / "models").iterdir()), [])
        self.assertEqual([ln["text"] for ln in p.state()["lines"]], ["kept"])

    def installed_splitting(self, p):
        diarize.tool_path(p.dir).parent.mkdir(parents=True)
        diarize.tool_path(p.dir).write_bytes(b"tool")
        (diarize.diarizer_dir(p.dir) / "model.onnx").write_bytes(b"m" * 3_000_000)

    @unittest.skipUnless(diarize.platform_name(), "needs a sherpa-onnx build")
    def test_speaker_splitting_can_be_deleted(self):
        p, url = self.serve()
        upload(p, "a.wav", wav())
        rid = p.state()["recordings"][0]["id"]
        p.update_recording(rid, split=True)
        p.replace_lines(rid, [seg(0, "kept")])
        self.installed_splitting(p)
        speakers = p.state()["speakers"]
        self.drive("deleteSplitting", url)
        self.assertFalse(diarize.diarizer_dir(p.dir).exists())
        state = p.state()
        self.assertEqual([ln["text"] for ln in state["lines"]], ["kept"])
        self.assertEqual(state["speakers"], speakers)
        self.assertEqual([r["name"] for r in state["recordings"]], ["a"])

    @unittest.skipUnless(diarize.platform_name(), "needs a sherpa-onnx build")
    def test_speaker_splitting_can_be_deleted_without_a_recording(self):
        p, url = self.serve()
        self.installed_splitting(p)
        self.drive("deleteSplitting", url)
        self.assertFalse(diarize.diarizer_dir(p.dir).exists())

    def test_files_that_cannot_be_read_and_the_warning_stay_on_the_page(self):
        class Fallback(FakeEngine):
            def __init__(self, model_name, prefer_cpu, on_status, cancelled=None):
                self.device = "cpu"
                on_status(note="Could not use the graphics card (no memory).")

            def transcribe(self, path, language, prompt, clip=None):
                if not path.stat().st_size:
                    raise BadAudio("The file is empty.")
                return super().transcribe(path, language, prompt, clip)

        p, url = self.serve(Fallback)
        upload(p, "good.wav", wav()), upload(p, "broken.wav", b"")
        p.replace_lines(p.state()["recordings"][1]["id"], [seg(0, "from before")])
        with mock.patch.object(models, "load_dir", lambda *a: self.tmp):
            self.drive("unreadFile", url)

    def test_the_windows_app_names_its_own_data_folder(self):
        _, url = self.serve()
        self.drive("folderFromSource", url)
        with mock.patch.object(sys, "frozen", True, create=True):
            self.drive("folderPackaged", url)

    def test_the_busy_bar_fades_with_reduced_motion(self):
        _, url = self.serve()
        self.drive("reducedMotion", url)

    def test_an_unreadable_project_file_is_shown(self):
        (self.tmp / "work").mkdir()
        (self.tmp / "work" / "project.json").write_bytes(b"{broken")
        with redirect_stdout(io.StringIO()):
            _, url = self.serve()
        self.drive("notice", url)
