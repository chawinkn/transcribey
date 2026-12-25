import http.client
import io
import json
import signal
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from helpers import FakeEngine, hold_open, seg, upload, wav

from transcribey import __main__, diarize, project, server
from transcribey.project import Project
from transcribey.transcribe import (
    Job,
)


class ServerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = Project(Path(tmp.name))
        self.srv = server.make_server("127.0.0.1", 0, p, Job(p, FakeEngine))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.installs.close)
        self.addCleanup(self.srv.shutdown)

    def request(self, method, path, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        self.addCleanup(c.close)
        c.request(method, path, headers=headers or {})
        r = c.getresponse()
        return r.status, r.getheader("Content-Type"), r.read()

    def test_separate_route_and_downloads(self):
        p = self.srv.project
        upload(p, "1-a.wav", wav()), upload(p, "2-b.wav", wav())
        for r in p.state()["recordings"]:
            p.replace_lines(r["id"], [seg(0, "hello")])

        def post(body):
            c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
            self.addCleanup(c.close)
            c.request("POST", "/api/separate", json.dumps(body))
            r = c.getresponse()
            return r.status, json.loads(r.read())

        def download():
            c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
            self.addCleanup(c.close)
            c.request("GET", "/export.srt")
            r = c.getresponse()
            r.read()
            return r.getheader("Content-Type"), r.getheader("Content-Disposition")

        for bad in ({}, {"separate": "true"}, {"separate": 1}):
            self.assertEqual(post(bad), (400, {"error": "separate must be true or false"}))
        self.assertIs(p.state()["separate"], False)
        self.assertEqual(
            download(), ("text/plain; charset=utf-8", 'attachment; filename="transcript.srt"')
        )
        self.assertEqual(post({"separate": True}), (200, {"ok": True}))
        self.assertEqual(
            download(), ("application/zip", 'attachment; filename="transcript-srt.zip"')
        )

    def test_pages_and_assets(self):
        status, ctype, body = self.request("GET", "/")
        self.assertEqual((status, ctype), (200, "text/html; charset=utf-8"))
        self.assertIn(b'href="/style.css"', body)
        self.assertIn(b'src="/app.js"', body)
        for path, want in (
            ("/app.js", "text/javascript; charset=utf-8"),
            ("/style.css", "text/css; charset=utf-8"),
            ("/inter.woff2", "font/woff2"),
            ("/noto-sans-thai.woff2", "font/woff2"),
            ("/jetbrains-mono.woff2", "font/woff2"),
        ):
            status, ctype, body = self.request("GET", path)
            self.assertEqual((status, ctype), (200, want))
            self.assertTrue(body)

    def test_no_other_page_can_frame_the_app(self):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        self.addCleanup(c.close)
        c.request("GET", "/")
        self.assertEqual(c.getresponse().getheader("X-Frame-Options"), "DENY")

    def test_fonts_are_cached_but_pages_are_not(self):
        def cache_control(path):
            c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
            self.addCleanup(c.close)
            c.request("GET", path)
            r = c.getresponse()
            r.read()
            return r.getheaders(), r.getheader("Cache-Control")

        headers, value = cache_control("/inter.woff2")
        self.assertEqual(value, "public, max-age=604800")
        self.assertEqual(sum(k.lower() == "cache-control" for k, _ in headers), 1)
        self.assertEqual(cache_control("/")[1], "no-store")
        self.assertEqual(cache_control("/style.css")[1], "no-store")

    def test_blocks_foreign_host_and_origin(self):
        self.assertEqual(self.request("GET", "/", {"Host": "evil.example"})[0], 403)
        host = f"127.0.0.1:{self.srv.server_address[1]}"
        self.assertEqual(
            self.request("POST", "/api/cancel", {"Host": host, "Origin": "http://evil.example"})[0],
            403,
        )
        self.assertEqual(
            self.request("POST", "/api/cancel", {"Host": host, "Origin": f"http://{host}"})[0], 200
        )

    def post(self, path, body):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        self.addCleanup(c.close)
        c.request("POST", path, json.dumps(body))
        r = c.getresponse()
        return r.status, json.loads(r.read())

    def state(self):
        return json.loads(self.request("GET", "/api/state")[2])

    def test_a_recording_in_a_run_cannot_change_split_speaker_or_be_removed(self):
        p, job = self.srv.project, self.srv.job
        for name in ("a.wav", "b.wav", "c.wav"):
            upload(p, name, wav())
        a, b, c = [r["id"] for r in p.state()["recordings"]]
        go = threading.Event()

        class Waiting(FakeEngine):
            def transcribe(self, path, language, prompt, clip=None):
                go.wait(10)
                return super().transcribe(path, language, prompt, clip)

        job.engine_cls = Waiting
        ok, busy = (200, {"ok": True}), (400, {"error": "Stop the transcription first"})
        for opts in ({}, {"start": 0, "end": 1}, {"check": True}):
            go.clear()
            if opts.get("check"):
                Waiting.voice = lambda self, path: go.wait(10) and []
            ids = [a] if "start" in opts else [a, b]
            self.assertEqual(job.start({"recordings": ids, "model": "m", **opts}), {"ok": True})
            for rid in ids:
                for change in ({"split": True}, {"speaker": "new"}):
                    self.assertEqual(self.post("/api/recording", {"id": rid, **change}), busy)
                self.assertEqual(self.post("/api/recording/remove", {"id": rid}), busy)
                self.assertEqual(self.post("/api/recording", {"id": rid, "name": "n"}), ok)
            self.assertEqual(self.post("/api/recording", {"id": c, "split": True}), ok)
            self.assertEqual(self.post("/api/recording", {"id": c, "split": False}), ok)
            go.set()
            job.wait(10)
        self.assertEqual(self.post("/api/recording/remove", {"id": a}), ok)

    def test_the_page_is_told_about_an_unreadable_project_file(self):
        self.assertIsNone(self.state()["notice"])
        self.assertIsNone(self.state()["kept_audio"])
        self.assertIsNone(self.state()["kept_projects"])
        self.srv.project.notice = "kept as project.broken.json"
        self.assertEqual(self.state()["notice"], "kept as project.broken.json")

    def test_a_held_audio_file_is_reported(self):
        p = self.srv.project
        upload(p, "a.wav", wav()), upload(p, "b.wav", wav())
        a, b = [r["id"] for r in p.state()["recordings"]]
        left = (200, {"ok": True, "left": str(p.dir / "audio")})
        with mock.patch.object(project, "DELETE_WAIT", 0, create=True):
            with hold_open({f"{a}.wav", f"{b}.wav"}):
                self.assertEqual(self.post("/api/recording/remove", {"id": a}), left)
                self.assertEqual(self.post("/api/reset", {}), left)
        self.assertEqual(self.post("/api/reset", {}), (200, {"ok": True}))

    def test_install_routes(self):
        env = self.state()["env"]
        self.assertEqual(env["diarizer"]["size"], diarize.SIZE)
        keys = {"name", "title", "note", "quality", "size", "thai", "slow", "state"}
        for model in env["models"]:
            self.assertLessEqual(keys | {"removable"}, set(model))
        self.assertEqual(json.loads(self.request("GET", "/api/installs")[2]), {"items": {}})
        for path, name, error in (
            ("/api/install", "nope", "Unknown model"),
            ("/api/install/cancel", None, "Unknown model"),
            ("/api/install/remove", ["small"], "Unknown model"),
            ("/api/install/remove", "typhoon", "This model cannot be deleted"),
        ):
            self.assertEqual(self.post(path, {"name": name}), (400, {"error": error}))
        self.assertEqual(self.post("/api/install/cancel", {"name": "small"}), (200, {"ok": True}))
        folder = self.srv.project.dir / "models" / "typhoon"
        folder.mkdir(parents=True)
        self.assertEqual(self.post("/api/install/remove", {"name": "typhoon"}), (200, {"ok": True}))
        self.assertFalse(folder.exists())

    def test_state_says_whether_the_app_is_packaged(self):
        self.assertIs(self.state()["env"]["packaged"], False)
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertIs(self.state()["env"]["packaged"], True)

    def test_recording_and_speaker_routes(self):
        p = self.srv.project
        upload(p, "a.wav", wav()), upload(p, "b.wav", wav())
        a, b = [r["id"] for r in p.state()["recordings"]]
        self.assertIn(self.state()["env"]["diarizer"]["state"], ("missing", "unsupported"))
        self.assertEqual(self.request("GET", f"/audio/{a}")[0], 200)
        pa, pb = [s["id"] for s in p.state()["speakers"]]
        ok = (200, {"ok": True})
        self.assertEqual(self.post("/api/recording", {"id": a, "name": "Call"}), ok)
        self.assertEqual(self.post("/api/recording", {"id": b, "speaker": pa}), ok)
        self.assertEqual(self.state()["recordings"][1]["speaker"], pa)
        self.assertEqual(self.post("/api/recording", {"id": b, "split": True}), ok)
        self.assertIsNone(self.state()["recordings"][1]["speaker"])
        self.assertEqual(self.post("/api/recording", {"id": "nope", "split": True}), ok)
        self.assertEqual(self.post("/api/recording", {"id": b, "split": False}), ok)
        new = self.state()["recordings"][1]["speaker"]
        self.assertNotIn(new, (None, pa, pb))
        self.assertEqual(self.post("/api/speaker/merge", {"from": new, "into": pa}), ok)
        self.assertEqual(self.state()["speakers"], [{"id": pa, "name": "Call"}])
        status, got = self.post("/api/line/add", {"rec": a, "start": 1, "end": 2})
        self.assertEqual((status, got["line"]["rec"], got["line"]["spk"]), (200, a, pa))
        self.assertEqual(self.post("/api/line/add", {"rec": "no", "start": 1, "end": 2})[0], 400)
        self.assertEqual(self.post("/api/missed/dismiss", {"rec": a, "start": 1, "end": 2}), ok)
        self.assertEqual(self.state()["recordings"][0]["dismissed"], [[1, 2]])
        self.assertEqual(self.post("/api/recording/remove", {"id": a}), ok)
        self.assertEqual([r["id"] for r in self.state()["recordings"]], [b])
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        self.addCleanup(c.close)
        c.request("POST", "/api/speaker/remove", "{}")
        self.assertEqual(c.getresponse().status, 404)


class ShutdownTest(unittest.TestCase):
    STOPS = [n for n in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, n)]

    def setUp(self):
        for name in self.STOPS:
            number = getattr(signal, name)
            self.addCleanup(signal.signal, number, signal.getsignal(number))
            signal.signal(number, signal.SIG_DFL)

    def test_interrupting_the_server_cancels_the_job_and_waits_for_it(self):
        for name in self.STOPS[1:]:
            number = getattr(signal, name)
            signal.signal(number, signal.SIG_DFL)
            httpd, job = mock.Mock(), mock.Mock(running=True)
            httpd.serve_forever.side_effect = lambda n=number: signal.getsignal(n)()
            with redirect_stdout(io.StringIO()) as out:
                __main__.serve(httpd, job)
            job.cancel.assert_called_once_with()
            job.wait.assert_called_once_with(5)
            httpd.installs.close.assert_called_once_with()
            self.assertIn("Bye.", out.getvalue())

    @unittest.skipUnless(hasattr(signal, "SIGHUP"), "needs SIGHUP")
    def test_an_ignored_hangup_stays_ignored(self):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        __main__.serve(mock.Mock(), mock.Mock(running=False))
        self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)

    def test_starting_the_app_removes_audio_left_by_an_interrupted_split(self):
        with tempfile.TemporaryDirectory() as tmp:
            left = Path(tmp) / "diarizer" / "split-left.wav"
            left.parent.mkdir()
            left.write_bytes(b"x")
            with (
                mock.patch.object(__main__, "serve"),
                mock.patch.object(server, "make_server"),
                mock.patch.object(__main__.transcribe, "add_nvidia_dll_dirs"),
                mock.patch.object(sys, "argv", ["transcribey", "--data", tmp, "--no-browser"]),
                redirect_stdout(io.StringIO()),
            ):
                __main__.main()
            self.assertFalse(left.exists())


if __name__ == "__main__":
    unittest.main()
