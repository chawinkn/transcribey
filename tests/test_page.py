"""The page's own logic, in headless Chrome against a real server (tests/page.js drives it)."""

import io
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from helpers import FakeEngine, hold_open, seg, upload, wav

from transcribey import project, server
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

    def serve(self):
        p = Project(self.tmp / "work")
        srv = server.make_server("127.0.0.1", 0, p, Job(p, FakeEngine))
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

    def test_an_unreadable_project_file_is_shown(self):
        (self.tmp / "work").mkdir()
        (self.tmp / "work" / "project.json").write_bytes(b"{broken")
        with redirect_stdout(io.StringIO()):
            _, url = self.serve()
        self.drive("notice", url)
