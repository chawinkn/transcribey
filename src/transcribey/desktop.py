"""The packaged Windows app: the page in a window of its own. `--convert SRC DST` converts a
downloaded model instead."""

import ctypes
import multiprocessing
import os
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

from . import convert_weights, installs, server, transcribe
from .project import Project, remove_split_audio

TITLE = "Transcribey"  # also the mutex name, which installer.iss names as AppMutex
PORT = 48765  # fixed, because the page's localStorage belongs to the port
SAVE_SECONDS = 2
WEBVIEW2_URL = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
MB_OKCANCEL, MB_YESNO, MB_ICONWARNING = 0x1, 0x4, 0x30
MB_DEFBUTTON2, MB_TASKMODAL = 0x100, 0x2000
IDOK, IDYES = 1, 6


def _std_streams():
    """A windowed app has no stdout or stderr. A parent's pipe is used when there is one."""
    for fd, name in ((1, "stdout"), (2, "stderr")):
        if getattr(sys, name) is None:
            try:
                stream = open(fd, "w", encoding="utf-8", errors="replace", closefd=False)
            except OSError:
                stream = open(os.devnull, "w")
            setattr(sys, name, stream)


def _convert(argv):
    # caught, because an unhandled exception opens a dialog that the parent would wait on
    try:
        convert_weights.main(argv)
    except Exception:
        traceback.print_exc()
        sys.stderr.flush()
        sys.exit(1)


def _already_running():
    """Whether another copy holds the mutex. This one then holds it until the process ends."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CreateMutexW(None, False, TITLE)
    return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS


def _show_other():
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowW.restype = ctypes.c_void_p
    user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    for function in (user32.IsIconic, user32.SetForegroundWindow):
        function.argtypes = [ctypes.c_void_p]
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    hwnd = user32.FindWindowW(None, TITLE)
    if hwnd:
        if user32.IsIconic(hwnd):  # restoring a maximized window would shrink it
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)


def _message(text, flags):
    user32 = ctypes.WinDLL("user32")
    user32.MessageBoxW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_uint,
    ]
    return user32.MessageBoxW(None, text, TITLE, flags | MB_ICONWARNING | MB_TASKMODAL)


def _has_webview2():
    # without it pywebview falls back to Internet Explorer, which cannot run the page
    from webview.platforms import winforms

    return winforms.renderer == "edgechromium"


def listen(project, job):
    try:
        return server.make_server("127.0.0.1", PORT, project, job)
    except OSError:
        return server.make_server("127.0.0.1", 0, project, job)


def close_handler(window, job, downloads):
    """The window's closing event: False keeps the window open."""
    confirmed = False

    def destroy_later():
        time.sleep(SAVE_SECONDS)
        window.destroy()

    def closing():
        nonlocal confirmed
        if confirmed:
            return True
        busy = job.running or any(
            item["phase"] in installs.ACTIVE for item in downloads.status().values()
        )
        question = "A transcription or download is still running. Close Transcribey and stop it?"
        if busy and _message(question, MB_YESNO | MB_DEFBUTTON2) != IDYES:
            return False
        confirmed = True
        # the page saves an edit shortly after the typing stops, so it stays alive for a moment
        window.hide()
        threading.Thread(target=destroy_later, daemon=True).start()
        return False

    return closing


def run(webview, data):
    transcribe.add_nvidia_dll_dirs()
    project = Project(data)
    job = transcribe.Job(project)
    httpd = listen(project, job)
    remove_split_audio(project.dir)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        window = webview.create_window(
            TITLE,
            f"http://127.0.0.1:{httpd.server_address[1]}",
            width=1100,
            height=800,
            min_size=(480, 600),
            text_select=True,
        )
        window.events.closing += close_handler(window, job, httpd.installs)
        webview.settings["ALLOW_DOWNLOADS"] = True  # the exports are downloads
        webview.start(
            gui="edgechromium", private_mode=False, storage_path=str(project.dir / "window")
        )
    finally:
        httpd.shutdown()
        httpd.server_close()
        server.stop_work(httpd, job)


def main():
    _std_streams()  # before freeze_support, which never returns in the engine's process
    multiprocessing.freeze_support()
    if sys.argv[1:2] == ["--convert"]:
        return _convert(sys.argv[2:])
    if _already_running():
        return _show_other()
    import webview

    if not _has_webview2():
        text = (
            "Transcribey needs Microsoft Edge WebView2, which is not on this computer. "
            "Click OK to download it, install it, and then open Transcribey again."
        )
        if _message(text, MB_OKCANCEL) == IDOK:
            webbrowser.open(WEBVIEW2_URL)
        return
    run(webview, Path(os.environ["LOCALAPPDATA"]) / TITLE)
