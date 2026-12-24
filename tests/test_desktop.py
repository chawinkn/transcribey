import io
import os
import socket
import sys
import tempfile
import time
import unittest
import urllib.request
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from helpers import FakeEngine

from transcribey import desktop, transcribe
from transcribey.project import Project


class ListenTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Project(Path(tmp.name))
        self.job = transcribe.Job(self.project, FakeEngine)

    def listen(self):
        httpd = desktop.listen(self.project, self.job)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.installs.close)
        return httpd.server_address[1]

    def test_a_taken_port_gives_another(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            with mock.patch.object(desktop, "PORT", taken.getsockname()[1]):
                port = self.listen()
            self.assertNotIn(port, (0, taken.getsockname()[1]))


class RunTest(unittest.TestCase):
    def test_the_window_shows_the_page_and_closing_it_stops_the_server(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        webview, seen = mock.MagicMock(), {}
        webview.settings = {}

        def start(**kw):
            url = webview.create_window.call_args.args[1]
            with urllib.request.urlopen(url, timeout=5) as reply:
                seen.update(url=url, status=reply.status, **kw)

        webview.start.side_effect = start
        with mock.patch.object(desktop, "PORT", 0):
            desktop.run(webview, Path(tmp.name))
        self.assertEqual((seen["status"], seen["private_mode"]), (200, False))
        self.assertTrue(webview.settings["ALLOW_DOWNLOADS"])
        with self.assertRaises(OSError):
            urllib.request.urlopen(seen["url"], timeout=1)


class CloseTest(unittest.TestCase):
    def setUp(self):
        self.window, self.job, self.downloads = mock.Mock(), mock.Mock(), mock.Mock()
        self.job.running = False
        self.downloads.status.return_value = {"small": {"phase": "done"}}
        for name, value in (("SAVE_SECONDS", 0), ("_message", mock.Mock())):
            patcher = mock.patch.object(desktop, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.closing = desktop.close_handler(self.window, self.job, self.downloads)

    def assert_closes(self):
        self.assertFalse(self.closing())  # held back while the page saves
        self.window.hide.assert_called_once()
        end = time.time() + 5
        while not self.window.destroy.called and time.time() < end:
            time.sleep(0.01)
        self.window.destroy.assert_called_once()
        self.assertTrue(self.closing())

    def test_nothing_running_closes_without_a_question(self):
        self.assert_closes()
        desktop._message.assert_not_called()

    def test_no_keeps_the_window_while_something_runs(self):
        desktop._message.return_value = 7  # IDNO
        for running, phase in ((True, "done"), (False, "downloading"), (False, "waiting")):
            self.job.running = running
            self.downloads.status.return_value = {"small": {"phase": phase}}
            self.assertFalse(self.closing())
        self.assertEqual(desktop._message.call_count, 3)
        self.window.hide.assert_not_called()
        self.window.destroy.assert_not_called()

    def test_yes_closes_while_something_runs(self):
        self.job.running = True
        desktop._message.return_value = desktop.IDYES
        self.assert_closes()
        desktop._message.assert_called_once()


class ConvertModeTest(unittest.TestCase):
    def test_a_failure_prints_why_and_exits_with_1(self):
        missing = os.path.join(tempfile.gettempdir(), "no-such-model")
        err = io.StringIO()
        argv = ["Transcribey.exe", "--convert", missing, missing + "-out"]
        with mock.patch.object(sys, "argv", argv), redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                desktop.main()
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("Error", err.getvalue().strip().splitlines()[-1])
