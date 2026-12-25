import errno
import io
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from helpers import FakeEngine

from transcribey import desktop, project, transcribe
from transcribey.project import FolderInUse, Project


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


def area(x, y, width, height):
    return SimpleNamespace(X=x, Y=y, Width=width, Height=height)


class FittedTest(unittest.TestCase):
    def test_the_window_is_no_larger_than_the_area_and_centered_in_it(self):
        for window, space, expected in (
            ((1100, 800), (0, 0, 1920, 1040), (410, 120, 1100, 800)),
            ((1100, 800), (0, 0, 1366, 728), (133, 0, 1100, 728)),
            ((1650, 1200), (0, 0, 1920, 1008), (135, 0, 1650, 1008)),
            ((1100, 800), (0, 0, 1024, 728), (0, 0, 1024, 728)),
            ((1100, 800), (60, 40, 1860, 1000), (440, 140, 1100, 800)),
            ((1100, 800), (-1366, 0, 1366, 728), (-1233, 0, 1100, 728)),
        ):
            with self.subTest(window=window, space=space):
                self.assertEqual(desktop.fitted(*window, area(*space)), expected)


class RunTest(unittest.TestCase):
    def test_the_window_shows_the_page_and_closing_it_stops_the_server(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        webview, seen = mock.MagicMock(), {}
        webview.settings = {}
        window = webview.create_window.return_value
        window.native.Width, window.native.Height = 1100, 800
        microsoft, drawing, forms = mock.MagicMock(), mock.MagicMock(), mock.MagicMock()
        changed = microsoft.SystemEvents.UserPreferenceChanged
        forms.Screen.FromControl.return_value.WorkingArea = area(0, 0, 1366, 728)
        form_closing = window.native.FormClosing
        hooks = []
        window.events.before_show.__iadd__.side_effect = lambda hook: hooks.append(hook)
        for patcher in (
            mock.patch.dict(os.environ),
            mock.patch.dict(
                sys.modules,
                {
                    "Microsoft": mock.MagicMock(),
                    "Microsoft.Win32": microsoft,
                    "System": mock.MagicMock(),
                    "System.Drawing": drawing,
                    "System.Windows": mock.MagicMock(),
                    "System.Windows.Forms": forms,
                },
            ),
            mock.patch.object(desktop.server, "stop_work", wraps=desktop.server.stop_work),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        def start(**kw):
            url = webview.create_window.call_args.args[1]
            hooks[0]()  # the native window now exists
            with urllib.request.urlopen(url, timeout=5) as reply:
                seen.update(url=url, status=reply.status, **kw)

        webview.start.side_effect = start
        with mock.patch.object(desktop, "PORT", 0):
            desktop.run(webview, Path(tmp.name))
        self.assertEqual((seen["status"], seen["private_mode"]), (200, False))
        self.assertTrue(webview.settings["ALLOW_DOWNLOADS"])
        with self.assertRaises(OSError):
            urllib.request.urlopen(seen["url"], timeout=1)
        desktop.server.stop_work.assert_called_once()
        form_closing.__iadd__.assert_called_once()
        window.native.SetBounds.assert_called_once_with(133, 0, 1100, 728)
        changed.__iadd__.assert_called_once()
        color = webview.create_window.call_args.kwargs["background_color"]
        self.assertEqual(color, desktop.background())

        repaint = changed.__iadd__.call_args.args[0]  # as when the Windows theme changes
        with mock.patch.object(desktop, "background", return_value="#123456"):
            repaint(None, None)
        drawing.ColorTranslator.FromHtml.assert_called_once_with("#123456")
        painted = drawing.ColorTranslator.FromHtml.return_value
        self.assertIs(window.native.BackColor, painted)
        self.assertIs(window.native.browser.webview.DefaultBackgroundColor, painted)


class BackgroundTest(unittest.TestCase):
    def color(self, value):
        winreg = mock.MagicMock()
        winreg.QueryValueEx.side_effect = [value]
        with mock.patch.dict(sys.modules, {"winreg": winreg}):
            return desktop.background()

    def test_it_is_the_page_color_of_the_windows_app_theme(self):
        css = (Path(desktop.__file__).parent / "static" / "style.css").read_text(encoding="utf-8")
        light, dark = (part.split(";")[0] for part in css.split("--bg: ")[1:3])
        self.assertEqual(self.color((1, 4)), light)
        self.assertEqual(int(self.color((0, 4))[1:], 16), int(dark[1:] * 2, 16))

    def test_an_unset_theme_is_light(self):
        self.assertEqual(self.color(FileNotFoundError()), desktop.LIGHT)


class FolderInUseTest(unittest.TestCase):
    def test_a_folder_in_use_gives_a_message_and_no_window(self):
        webview, error = mock.MagicMock(), FolderInUse("Another Transcribey is already using it.")
        with mock.patch.dict(os.environ), mock.patch.object(desktop, "_message") as message:
            with mock.patch.object(desktop, "Project", side_effect=error):
                desktop.run(webview, Path("data"))
        message.assert_called_once_with(str(error), 0)
        webview.create_window.assert_not_called()

    def run_with_the_real_lock(self, data):
        """(the text of the one message, the webview). helpers replaces the lock on Windows."""
        webview = mock.MagicMock()
        with (
            mock.patch.dict(os.environ),
            mock.patch.object(project, "lock_folder", project._FolderLock),
            mock.patch.object(desktop, "_message") as message,
        ):
            desktop.run(webview, data)
        message.assert_called_once()
        return message.call_args.args[0], webview

    def test_a_file_that_cannot_be_opened_gives_a_message_that_names_it_and_no_window(self):
        for name in ("project.json", "transcribey.lock"):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / name).mkdir()  # opening it raises OSError
                text, webview = self.run_with_the_real_lock(Path(tmp))
                self.assertIn(f"can't open {Path(tmp) / name} (", text)
                self.assertIn("The file was not changed.", text)
                webview.create_window.assert_not_called()
                self.assertTrue((Path(tmp) / name).is_dir())
                self.assertEqual(list(Path(tmp).glob("project.broken-*")), [])

    def test_the_message_about_a_folder_in_use_names_no_command_line_option(self):
        busy = OSError(errno.EACCES, "locked")
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(project, "_lock_file", side_effect=busy),
            mock.patch.object(project, "LOCK_WAIT", 0),
        ):
            text, _ = self.run_with_the_real_lock(Path(tmp))
        self.assertIn("already using", text)
        self.assertNotIn("--data", text)


class CloseTest(unittest.TestCase):
    def setUp(self):
        self.window, self.job, self.downloads = mock.Mock(), mock.Mock(), mock.Mock()
        self.job.running = False
        self.window.evaluate_js.return_value = False  # the page holds no unsaved edit
        self.downloads.status.return_value = {"small": {"phase": "done"}}
        for name, value in (("SAVE_SECONDS", 0), ("PAGE_SECONDS", 0.2), ("_message", mock.Mock())):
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

    def test_blur_runs_before_the_window_goes_and_its_failure_does_not_matter(self):
        blurred = threading.Event()

        def blur(script):
            blurred.set()
            raise RuntimeError("no page")

        def save_wait(seconds):
            blurred.wait(1)  # the blur has its own thread
            self.window.save_wait()

        self.window.run_js.side_effect = blur
        with (
            mock.patch.object(desktop, "time") as clock,
            mock.patch.object(threading, "excepthook"),
        ):
            clock.sleep.side_effect = save_wait
            self.assert_closes()
        self.assertEqual(
            self.window.mock_calls,
            [
                mock.call.hide(),
                mock.call.run_js("document.activeElement?.blur()"),
                mock.call.save_wait(),
                mock.call.evaluate_js(desktop.UNSAVED),
                mock.call.destroy(),
            ],
        )

    def wait_for(self, done):
        end = time.time() + 5
        while not done() and time.time() < end:
            time.sleep(0.01)
        self.assertTrue(done())

    def test_unsaved_edits_show_the_window_again_and_ask(self):
        self.window.evaluate_js.return_value = True
        desktop._message.return_value = 7  # IDNO
        for times in (1, 2):  # after a No, the next close asks again
            self.assertFalse(self.closing())
            self.wait_for(lambda n=times: desktop._message.call_count == n)
            self.wait_for(lambda n=times: self.window.show.call_count == n)
            time.sleep(0.05)
        self.window.destroy.assert_not_called()
        self.assertEqual(self.window.evaluate_js.call_args.args, (desktop.UNSAVED,))
        self.assertIn("Close anyway?", desktop._message.call_args.args[0])
        front = 0x10000 | 0x40000  # MB_SETFOREGROUND and MB_TOPMOST
        self.assertEqual(desktop._message.call_args.args[1] & front, front)
        desktop._message.return_value = desktop.IDYES
        self.assertFalse(self.closing())
        self.wait_for(lambda: self.window.destroy.called)
        self.assertTrue(self.closing())

    def test_close_anyway_works_when_the_page_does_not_answer(self):
        stuck = threading.Event()
        self.addCleanup(stuck.set)
        desktop._message.return_value = desktop.IDYES
        self.window.run_js.side_effect = lambda script: stuck.wait()
        self.window.evaluate_js.side_effect = lambda script: stuck.wait()
        self.assertFalse(self.closing())
        self.wait_for(lambda: self.window.destroy.called)
        desktop._message.assert_called_once()

    def test_a_second_close_waits_for_the_page(self):
        answer = threading.Event()
        self.addCleanup(answer.set)
        self.window.evaluate_js.side_effect = lambda script: answer.wait() and False
        with mock.patch.object(desktop, "PAGE_SECONDS", 5):
            self.assertFalse(self.closing())
            self.assertFalse(self.closing())
            answer.set()
            self.wait_for(lambda: self.window.destroy.called)
        self.window.hide.assert_called_once()

    def test_a_shutdown_is_not_held_up_while_the_question_is_open(self):
        answered = threading.Event()
        self.addCleanup(answered.set)
        self.window.evaluate_js.return_value = True
        desktop._message.side_effect = lambda *a: answered.wait() and 7
        self.assertFalse(self.closing())
        self.wait_for(lambda: desktop._message.called)
        args = self.args("WindowsShutDown")
        desktop.form_closing(self.closing)(None, args)
        self.assertFalse(args.Cancel)

    def args(self, reason):
        args = mock.Mock(Cancel=False)
        args.CloseReason.ToString.return_value = reason
        return args

    def test_a_shutdown_closes_at_once_without_a_question(self):
        self.job.running = True
        handle = desktop.form_closing(self.closing)
        for reason in ("WindowsShutDown", "ApplicationExitCall"):
            args = self.args(reason)
            handle(None, args)
            self.assertFalse(args.Cancel)
        desktop._message.assert_not_called()
        self.window.hide.assert_not_called()

    def test_any_other_close_can_be_refused(self):
        self.job.running = True
        desktop._message.return_value = 7  # IDNO
        # what Windows Forms reports for the close button and for a WM_CLOSE from outside
        for reason in ("UserClosing", "TaskManagerClosing"):
            args = self.args(reason)
            desktop.form_closing(self.closing)(None, args)
            self.assertTrue(args.Cancel)

    def test_yes_closes_while_something_runs(self):
        self.job.running = True
        desktop._message.return_value = desktop.IDYES
        self.assert_closes()
        desktop._message.assert_called_once()


class OnlyCopyTest(unittest.TestCase):
    def only_copy(self, mutex, shown, wait=5):
        fakes = {
            "_take_mutex": mock.Mock(side_effect=mutex),
            "_show_other": mock.Mock(return_value=shown),
            "_message": mock.Mock(),
            "WAIT_SECONDS": wait,
        }
        with mock.patch.multiple(desktop, **fakes), mock.patch.object(desktop.time, "sleep"):
            return desktop._only_copy(), fakes["_show_other"], fakes["_message"]

    def test_a_visible_first_copy_is_shown(self):
        start, show, message = self.only_copy([False], True)
        self.assertFalse(start)
        show.assert_called_once()
        message.assert_not_called()

    def test_a_copy_that_finishes_closing_makes_way(self):
        start, _, message = self.only_copy([False, False, True], False)
        self.assertTrue(start)
        message.assert_not_called()

    def test_a_copy_that_stays_windowless_gives_a_message(self):
        start, _, message = self.only_copy(lambda: False, False, wait=0)
        self.assertFalse(start)
        self.assertIn("still starting or closing", message.call_args.args[0])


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
