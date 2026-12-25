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
from .project import FolderInUse, Project, remove_split_audio

TITLE = "Transcribey"  # also the mutex name, which installer.iss names as AppMutex
PORT = 48765  # fixed, because the page's localStorage belongs to the port
SAVE_SECONDS = 2
PAGE_SECONDS = 5  # for the page to say whether edits are unsaved
# the page cancels its own beforeunload while the server has not confirmed an edit
UNSAVED = '!window.dispatchEvent(new Event("beforeunload", { cancelable: true }))'
UNSAVED_QUESTION = "Some edits are not saved yet, and closing now loses them. Close anyway?"
WAIT_SECONDS = 15  # for another copy that is starting or closing
WEBVIEW2_URL = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
# --bg in style.css: what shows wherever the page is not painted yet, instead of white
LIGHT, DARK = "#eef0ff", "#000000"
THEME_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
MB_OKCANCEL, MB_YESNO, MB_ICONWARNING = 0x1, 0x4, 0x30
MB_DEFBUTTON2, MB_TASKMODAL = 0x100, 0x2000
MB_SETFOREGROUND, MB_TOPMOST = 0x10000, 0x40000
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


def _take_mutex():
    """Whether this is now the only copy. The handle then stays open until the process ends."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.CreateMutexW(None, False, TITLE)
    if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
        return True
    kernel32.CloseHandle(handle)  # or this process keeps the mutex alive itself
    return False


def _show_other():
    """Bring the other copy's window to the front; False when it shows none."""
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowExW.restype = ctypes.c_void_p
    user32.FindWindowExW.argtypes = [ctypes.c_void_p] * 2 + [ctypes.c_wchar_p] * 2
    user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    for function in (user32.IsWindowVisible, user32.IsIconic, user32.SetForegroundWindow):
        function.argtypes = [ctypes.c_void_p]
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    kind = ctypes.create_unicode_buffer(256)
    hwnd = user32.FindWindowExW(None, None, None, TITLE)
    while hwnd:
        user32.GetClassNameW(hwnd, kind, 256)
        # a folder window can have the same title; a message box with it is the app's own
        ours = kind.value.startswith("WindowsForms") or kind.value == "#32770"
        if ours and user32.IsWindowVisible(hwnd):
            if user32.IsIconic(hwnd):  # restoring a maximized window would shrink it
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            return True
        hwnd = user32.FindWindowExW(None, hwnd, None, TITLE)
    return False


def _only_copy():
    """True when this copy is to start; else the other one is shown, or the user is told."""
    end = time.monotonic() + WAIT_SECONDS
    while not _take_mutex():
        if _show_other():
            return False
        if time.monotonic() > end:
            _message("Transcribey is still starting or closing. Try again in a moment.", 0)
            return False
        time.sleep(0.2)
    return True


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
    """What to do when the window is about to close: False keeps it open."""
    state = "open"  # then "saving" while the page saves, and "closing"

    def unsaved():
        """False only when the page says so: a page that does not answer counts as unsaved."""
        answer = []
        look = threading.Thread(
            target=lambda: answer.append(window.evaluate_js(UNSAVED)), daemon=True
        )
        look.start()
        look.join(PAGE_SECONDS)
        return answer != [False]

    def destroy_later():
        nonlocal state
        # a name saves when its field loses focus; run_js waits for the page, so not on this thread
        blur = ("document.activeElement?.blur()",)
        threading.Thread(target=window.run_js, args=blur, daemon=True).start()
        time.sleep(SAVE_SECONDS)
        if unsaved():
            window.show()
            # no window owns the box, so without these the app's own window can cover it
            front = MB_SETFOREGROUND | MB_TOPMOST
            if _message(UNSAVED_QUESTION, MB_YESNO | MB_DEFBUTTON2 | front) != IDYES:
                state = "open"
                return
        state = "closing"
        window.destroy()

    def closing():
        nonlocal state
        if state != "open":
            return state == "closing"
        busy = job.running or any(
            item["phase"] in installs.ACTIVE for item in downloads.status().values()
        )
        question = "A transcription or download is still running. Close Transcribey and stop it?"
        if busy and _message(question, MB_YESNO | MB_DEFBUTTON2) != IDYES:
            return False
        state = "saving"
        # the page saves an edit shortly after the typing stops, so it stays alive for a moment
        window.hide()
        threading.Thread(target=destroy_later, daemon=True).start()
        return False

    return closing


def form_closing(closing):
    """A FormClosing handler. pywebview's own closing event hides why the window closes."""

    def handle(sender, args):
        # a shutdown or log-off must not wait; the second reason follows it
        if args.CloseReason.ToString() in ("WindowsShutDown", "ApplicationExitCall"):
            return
        if not closing():
            args.Cancel = True

    return handle


def fitted(width, height, area):
    """(x, y, width, height) of a window no larger than `area`, centered in it."""
    width, height = min(width, area.Width), min(height, area.Height)
    return area.X + (area.Width - width) // 2, area.Y + (area.Height - height) // 2, width, height


def fit_to_screen(form):
    from System.Windows.Forms import Screen  # pythonnet, which pywebview loads on Windows

    # pywebview neither limits the window to the screen nor centers it
    area = Screen.FromControl(form).WorkingArea
    form.SetBounds(*fitted(form.Width, form.Height, area))


def background():
    """The page's background color under the Windows app theme."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, THEME_KEY) as key:
            light = winreg.QueryValueEx(key, "AppsUseLightTheme")[0]
    except (ImportError, OSError):  # an unset theme is light
        return LIGHT
    return LIGHT if light else DARK


def follow_theme(form):
    """Keep the color behind the page right when the theme changes while the app is open."""
    from Microsoft.Win32 import SystemEvents
    from System.Drawing import ColorTranslator

    def paint(sender, args):
        color = ColorTranslator.FromHtml(background())
        form.BackColor = color
        form.browser.webview.DefaultBackgroundColor = color

    SystemEvents.UserPreferenceChanged += paint  # raised on the window's own thread


def run(webview, data):
    transcribe.add_nvidia_dll_dirs()
    try:
        project = Project(data)
    except FolderInUse as e:  # a copy that is not this app, which the mutex cannot see
        _message(str(e), 0)
        return
    except OSError as e:
        _message(
            f"Transcribey can't open {e.filename or data} ({e.strerror or e}). Another program "
            "may be using it, or you may not have permission to change it. Close other programs "
            "or check the file's permissions, and then open Transcribey again. The file was not "
            "changed.",
            0,
        )
        return
    job = transcribe.Job(project)
    httpd = listen(project, job)
    remove_split_audio(project.dir)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    color = background()
    # WebView2 reads this before the color that pywebview sets takes effect, as AARRGGBB
    os.environ["WEBVIEW2_DEFAULT_BACKGROUND_COLOR"] = "0xFF" + color[1:]
    try:
        window = webview.create_window(
            TITLE,
            f"http://127.0.0.1:{httpd.server_address[1]}",
            width=1100,
            height=800,
            min_size=(480, 400),
            text_select=True,
            background_color=color,
        )
        closing = form_closing(close_handler(window, job, httpd.installs))

        def prepare_window():
            window.native.FormClosing += closing
            fit_to_screen(window.native)
            follow_theme(window.native)

        window.events.before_show += prepare_window  # the native window exists and is not shown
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
    if not _only_copy():
        return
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
