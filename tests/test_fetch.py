import hashlib
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from transcribey import fetch

DATA = bytes(range(256)) * 400
SHA = hashlib.sha256(DATA).hexdigest()


class FileServer:
    """Serves `files` on this computer. A request drops after `drop_after` bytes while `drops`
    is above 0; `ranges` records what each request asked for."""

    def __init__(self, test, files):
        self.files, self.drops, self.drop_after, self.resumes = files, 0, 0, True
        self.stall = 0  # seconds a dropping request stays silent before it closes
        self.ranges, self.errors = [], []  # statuses to answer before the file
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/away":
                    self.send_response(302)
                    self.send_header("Location", "http://example.invalid/x")
                    self.end_headers()
                    return
                data = outer.files.get(self.path)
                if data is None:
                    self.send_error(404)
                    return
                asked = self.headers.get("Range")
                outer.ranges.append(asked)
                if outer.errors:
                    self.send_error(outer.errors.pop(0))
                    return
                start = int(asked[6:-1]) if asked and outer.resumes else 0
                self.send_response(206 if start else 200)
                if start:
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                self.send_header("Content-Length", str(len(data) - start))
                self.end_headers()
                body = data[start:]
                if outer.drops:
                    outer.drops -= 1
                    body = body[: outer.drop_after]
                self.wfile.write(body)
                if len(body) < len(data) - start:
                    time.sleep(outer.stall)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
        test.addCleanup(srv.server_close)
        test.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_address[1]}"
        for patch in (
            mock.patch.object(
                fetch, "_secure", lambda url: url.startswith(("https://", "http://127.0.0.1"))
            ),
            mock.patch.object(fetch, "RETRY_WAIT", 0),
        ):
            patch.start()
            test.addCleanup(patch.stop)


class DownloadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "file"
        self.server = FileServer(self, {"/file": DATA})

    def get(self, path="/file", **kw):
        fetch.download(self.server.url + path, self.dest, **kw)

    def test_drops_continue_where_they_stopped_as_long_as_bytes_arrive(self):
        self.server.drops, self.server.drop_after = 9, 1000
        seen = []
        self.get(sha256=SHA, size=len(DATA), on_progress=lambda *a: seen.append(a))
        self.assertEqual(self.dest.read_bytes(), DATA)
        self.assertEqual(seen[-1], (len(DATA), len(DATA)))
        self.assertEqual(self.server.ranges, [None] + [f"bytes={n}000-" for n in range(1, 10)])

    def test_a_server_that_cannot_resume_starts_the_file_again(self):
        self.server.drops, self.server.drop_after, self.server.resumes = 1, 1000, False
        self.get(sha256=SHA)
        self.assertEqual(self.dest.read_bytes(), DATA)

    def test_it_gives_up_after_three_retries_without_new_bytes(self):
        for resumes, drop_after, got in ((True, 0, 0), (False, 10, 10)):
            self.server.ranges.clear()
            self.server.drops, self.server.drop_after = 99, drop_after
            self.server.resumes = resumes
            with self.assertRaisesRegex(OSError, f"stopped early \\({got} of {len(DATA)} bytes"):
                self.get()
            self.assertEqual(len(self.server.ranges), 4)

    def test_a_stalled_connection_is_retried(self):
        self.server.drops, self.server.drop_after, self.server.stall = 1, 1000, 1
        with mock.patch.object(fetch, "TIMEOUT", 0.2):
            self.get(sha256=SHA, size=len(DATA))
        self.assertEqual(self.server.ranges, [None, "bytes=1000-"])

    def test_wrong_content_is_refused(self):
        for kw, message in (
            ({"sha256": "0" * 64}, "checksum"),
            ({"size": 10}, "larger than expected"),
            ({"size": len(DATA) + 1}, "stopped early"),
        ):
            with self.assertRaisesRegex(OSError, message):
                self.get(**kw)

    def test_a_busy_or_failing_server_is_tried_again(self):
        self.server.errors = [429, 500, 503]
        self.get(sha256=SHA)
        self.assertEqual(len(self.server.ranges), 4)
        self.server.errors = [503] * 4
        with self.assertRaisesRegex(OSError, "answered 503"):
            self.get()

    def test_any_other_error_answer_is_final(self):
        self.server.errors = [403]
        with self.assertRaisesRegex(OSError, "answered 403"):
            self.get()
        self.assertEqual(len(self.server.ranges), 1)

    def test_cancelled(self):
        got = []
        with self.assertRaises(fetch.Cancelled):
            self.get(on_progress=lambda *a: got.append(a), cancelled=lambda: bool(got))


class HttpsTest(unittest.TestCase):
    def test_only_https_is_downloaded_also_after_a_redirect(self):
        with self.assertRaisesRegex(OSError, "without https"):
            fetch.download("http://example.invalid/x", "unused")
        server = FileServer(self, {})
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(OSError, "redirect away from https"):
                fetch.download(server.url + "/away", Path(tmp) / "x")


if __name__ == "__main__":
    unittest.main()
