"""Capture the app's window from the screen while it starts, is resized, is scrolled, cannot paint,
and loses its graphics process, and fail when a frame shows white. Windows only:
python packaging/check_window.py COMMAND... with the command that starts the app. The captures go
to dist/window-check."""

import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import winreg
import zlib
from ctypes import wintypes
from pathlib import Path

OUT = Path("dist/window-check")
THEMES = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
BACKGROUND = {"dark": (0, 0, 0), "light": (238, 240, 255)}  # --bg in style.css
WHITE_LIMIT = 0.05  # of the window's pixels; the dark page's white text stays under 2%
SHRINK = 2  # capture at half size
# a maximized window stays visible behind it, so no frame holds the desktop's own colors
BACKDROP = (
    "import tkinter; root = tkinter.Tk(); root.configure(bg='#ff00ff'); "
    "root.attributes('-fullscreen', True); root.mainloop()"
)
ASYNC = 0x4000  # SWP_ASYNCWINDOWPOS

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
ntdll = ctypes.WinDLL("ntdll")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
for function, result, arguments in (
    (user32.FindWindowExW, wintypes.HWND, [wintypes.HWND] * 2 + [wintypes.LPCWSTR] * 2),
    (user32.GetDC, wintypes.HDC, [wintypes.HWND]),
    (user32.GetClientRect, wintypes.BOOL, [wintypes.HWND, ctypes.c_void_p]),
    (user32.ClientToScreen, wintypes.BOOL, [wintypes.HWND, ctypes.c_void_p]),
    (user32.IsWindowVisible, wintypes.BOOL, [wintypes.HWND]),
    (user32.IsIconic, wintypes.BOOL, [wintypes.HWND]),
    (user32.ShowWindowAsync, wintypes.BOOL, [wintypes.HWND, ctypes.c_int]),
    (user32.SetForegroundWindow, wintypes.BOOL, [wintypes.HWND]),
    (
        user32.SetWindowPos,
        wintypes.BOOL,
        [wintypes.HWND] * 2 + [ctypes.c_int] * 4 + [ctypes.c_uint],
    ),
    (user32.ReleaseDC, ctypes.c_int, [wintypes.HWND, wintypes.HDC]),
    (gdi32.CreateCompatibleDC, wintypes.HDC, [wintypes.HDC]),
    (
        gdi32.CreateDIBSection,
        wintypes.HANDLE,
        [
            wintypes.HDC,
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            wintypes.HANDLE,
            wintypes.DWORD,
        ],
    ),
    (gdi32.SelectObject, wintypes.HANDLE, [wintypes.HDC, wintypes.HANDLE]),
    (gdi32.DeleteObject, wintypes.BOOL, [wintypes.HANDLE]),
    (gdi32.DeleteDC, wintypes.BOOL, [wintypes.HDC]),
    (gdi32.SetStretchBltMode, ctypes.c_int, [wintypes.HDC, ctypes.c_int]),
    (
        gdi32.StretchBlt,
        wintypes.BOOL,
        [wintypes.HDC]
        + [ctypes.c_int] * 4
        + [wintypes.HDC]
        + [ctypes.c_int] * 4
        + [wintypes.DWORD],
    ),
    (kernel32.OpenProcess, wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
    (kernel32.CloseHandle, wintypes.BOOL, [wintypes.HANDLE]),
    (ntdll.NtSuspendProcess, ctypes.c_long, [wintypes.HANDLE]),
    (ntdll.NtResumeProcess, ctypes.c_long, [wintypes.HANDLE]),
):
    function.restype, function.argtypes = result, arguments

WHITE = bytes(int(v >= 235) for v in range(256))
TEXT = bytes(int(v >= 120) for v in range(256))


class BitmapHeader(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("width", ctypes.c_long),
        ("height", ctypes.c_long),
        ("planes", wintypes.WORD),
        ("bits", wintypes.WORD),
        ("rest", wintypes.DWORD * 6),
    ]


class Frame:
    def __init__(self, width, height, pixels):
        self.width, self.height, self.pixels = width, height, pixels  # BGRA, top row first

    def share(self, table):
        """The share of pixels whose three colors are all marked in `table`."""
        marks = [int.from_bytes(self.pixels[c::4].translate(table), "little") for c in range(3)]
        count = self.width * self.height
        return (marks[0] & marks[1] & marks[2]).to_bytes(count, "little").count(1) / count

    def color(self, x, y):
        """(r, g, b) at a position given as shares of the width and the height."""
        at = (int(y * (self.height - 1)) * self.width + int(x * (self.width - 1))) * 4
        return tuple(self.pixels[at : at + 3][::-1])

    def save(self, path):
        rgb = bytearray(self.width * self.height * 3)
        for channel in range(3):
            rgb[channel::3] = self.pixels[2 - channel :: 4]
        row = self.width * 3
        lines = b"".join(b"\0" + rgb[y * row : (y + 1) * row] for y in range(self.height))
        size = self.width.to_bytes(4, "big") + self.height.to_bytes(4, "big")
        chunks = (
            (b"IHDR", size + b"\x08\x02\0\0\0"),
            (b"IDAT", zlib.compress(lines)),
            (b"IEND", b""),
        )
        png = b"\x89PNG\r\n\x1a\n"
        for kind, data in chunks:
            png += len(data).to_bytes(4, "big") + kind + data
            png += zlib.crc32(kind + data).to_bytes(4, "big")
        path.write_bytes(png)


def capture(hwnd):
    """The window's inner area as the screen shows it, or None while it has none."""
    rect, at = wintypes.RECT(), wintypes.POINT()
    if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        return None
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    user32.ClientToScreen(hwnd, ctypes.byref(at))
    width, height = rect.right // SHRINK, rect.bottom // SHRINK
    if width < 50 or height < 50:
        return None
    screen = user32.GetDC(None)
    memory = gdi32.CreateCompatibleDC(screen)
    header = BitmapHeader(ctypes.sizeof(BitmapHeader), width, -height, 1, 32)
    bits = ctypes.c_void_p()
    bitmap = gdi32.CreateDIBSection(memory, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
    old = gdi32.SelectObject(memory, bitmap)
    gdi32.SetStretchBltMode(memory, 3)  # COLORONCOLOR
    copied = gdi32.StretchBlt(
        memory, 0, 0, width, height, screen, at.x, at.y, rect.right, rect.bottom, 0x40CC0020
    )
    pixels = ctypes.string_at(bits, width * height * 4) if copied else None
    gdi32.SelectObject(memory, old)
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(memory)
    user32.ReleaseDC(None, screen)
    return Frame(width, height, pixels) if pixels else None


class Phase:
    def __init__(self, name):
        self.name, self.frames, self.worst, self.last = name, 0, -1.0, None

    def watch(self, hwnd, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            frame = capture(hwnd)
            if not frame:
                time.sleep(0.005)
                continue
            white = frame.share(WHITE)
            if not self.frames:
                frame.save(OUT / f"{self.name}-first.png")
            self.frames += 1
            self.last = frame
            if white > self.worst:
                self.worst, self.worst_frame = white, frame

    def report(self, limit=WHITE_LIMIT):
        if not self.frames:
            return f"{self.name}: no frame was captured"
        self.worst_frame.save(OUT / f"{self.name}-worst.png")
        self.last.save(OUT / f"{self.name}-last.png")
        print(f"{self.name}: {self.frames} frames, at most {self.worst:.1%} white", flush=True)
        if limit is not None and self.worst > limit:
            return f"{self.name}: a frame was {self.worst:.0%} white"


def theme(name):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, THEMES) as key:
        winreg.SetValueEx(key, "AppsUseLightTheme", 0, winreg.REG_DWORD, int(name == "light"))
    # what Windows sends to every window when the user changes the setting
    user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "ImmersiveColorSet", 2, 2000, None)


def find_window(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        hwnd = user32.FindWindowExW(None, None, None, "Transcribey")
        while hwnd:
            kind = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, kind, 256)
            if kind.value.startswith("WindowsForms") and user32.IsWindowVisible(hwnd):
                return hwnd
            hwnd = user32.FindWindowExW(None, hwnd, None, "Transcribey")
        time.sleep(0.002)
    raise SystemExit("FAIL: the app showed no window")


def webview_processes(folder, kind):
    """The process IDs of this app's WebView2 processes of one kind."""
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='msedgewebview2.exe'\" | "
        "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
    )
    found = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=60
    )
    processes = json.loads(found.stdout or "[]")
    processes = processes if isinstance(processes, list) else [processes]
    return [
        p["ProcessId"]
        for p in processes
        if f"--type={kind}" in (p["CommandLine"] or "") and folder.name in p["CommandLine"]
    ]


def size(hwnd, width, height):
    user32.SetWindowPos(hwnd, None, 0, 0, width, height, ASYNC | 0x0004)  # SWP_NOZORDER


def while_stopped(hwnd, folder, name):
    """Maximize a small window while the page cannot paint, and return what shows meanwhile."""
    size(hwnd, 560, 440)
    time.sleep(2)
    handles = [
        kernel32.OpenProcess(0x0800, False, pid)  # PROCESS_SUSPEND_RESUME
        for pid in webview_processes(folder, "renderer")
    ]
    if not handles:
        raise SystemExit("FAIL: the page's process was not found")
    phase = Phase(name)
    try:
        for handle in handles:
            ntdll.NtSuspendProcess(handle)
        user32.ShowWindowAsync(hwnd, 3)  # SW_MAXIMIZE
        phase.watch(hwnd, 2.5)
    finally:
        for handle in handles:
            ntdll.NtResumeProcess(handle)
            kernel32.CloseHandle(handle)
    time.sleep(1)
    user32.ShowWindowAsync(hwnd, 9)  # SW_RESTORE
    time.sleep(1)
    return phase


def behind(phase, mode):
    """A problem when the area that the page did not paint has another color than the page."""
    if not phase.frames:
        return f"{phase.name}: no frame was captured"
    found = phase.last.color(0.98, 0.98)
    print(f"{phase.name}: the unpainted corner is {found}", flush=True)
    if max(abs(a - b) for a, b in zip(found, BACKGROUND[mode])) > 12:
        return f"{phase.name}: the area behind the page is {found}, not {BACKGROUND[mode]}"


def run(command, mode, folder):
    theme(mode)
    env = dict(os.environ, LOCALAPPDATA=str(folder))
    problems = []
    start = Phase(f"{mode}-start")
    app = subprocess.Popen(command, env=env)
    try:
        hwnd = find_window(90)
        user32.SetForegroundWindow(hwnd)
        start.watch(hwnd, 10)
        # the light page is nearly white itself, so only its unpainted areas are compared
        limit = WHITE_LIMIT if mode == "dark" else None
        problems.append(start.report(limit))
        if mode == "dark" and (not start.frames or start.last.share(TEXT) > 0.3):
            problems.append("dark-start: the page did not turn dark, so the check proves nothing")

        if mode == "dark":
            resize = Phase("dark-resize")
            for width, height in ((500, 420), (1000, 720), (640, 700), (980, 450), (520, 430)) * 4:
                size(hwnd, width, height)
                resize.watch(hwnd, 0.25)
            problems.append(resize.report())

            maximize = Phase("dark-maximize-restore")
            for command_ in (3, 9, 3, 9, 6, 9, 3, 6, 9, 9):
                user32.ShowWindowAsync(hwnd, command_)
                maximize.watch(hwnd, 0.7)
            problems.append(maximize.report())

            size(hwnd, 900, 600)
            time.sleep(1)
            rect = wintypes.RECT()
            user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
            user32.SetCursorPos((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
            scroll = Phase("dark-scroll")
            scroll.watch(hwnd, 0.3)
            before = scroll.last
            for step in [-240] * 12 + [240] * 12:
                user32.mouse_event(0x0800, 0, 0, step, 0)  # MOUSEEVENTF_WHEEL
                scroll.watch(hwnd, 0.12)
                if step == -240 and before and scroll.last.pixels != before.pixels:
                    before = None  # the page moved
            problems.append(scroll.report())
            if before:
                problems.append("dark-scroll: the page did not scroll")

        stopped = while_stopped(hwnd, folder, f"{mode}-busy")
        problems += [stopped.report(limit), behind(stopped, mode)]

        if mode == "light":
            theme("dark")
            time.sleep(3)
            changed = while_stopped(hwnd, folder, "changed-to-dark-busy")
            problems.append(behind(changed, "dark"))
            changed.report(None)
        else:
            size(hwnd, 900, 600)
            time.sleep(1)
            old = webview_processes(folder, "gpu-process")
            if not old:
                problems.append("gpu: the graphics process was not found")
            gpu = Phase("dark-gpu-stopped")
            for pid in old:
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], check=False)
            gpu.watch(hwnd, 5)
            user32.ShowWindowAsync(hwnd, 3)
            gpu.watch(hwnd, 3)
            problems.append(gpu.report())
            new = webview_processes(folder, "gpu-process")
            text = gpu.last.share(TEXT) if gpu.frames else 0
            print(f"gpu: processes {old} then {new}; {text:.2%} of the last frame is text")
            if not set(new) - set(old):
                problems.append("gpu: no new graphics process started")
            if text < 0.003:
                problems.append("gpu: the page stayed blank after the graphics process stopped")
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(app.pid)], capture_output=True)
        app.wait(30)
        time.sleep(2)
    return [p for p in problems if p]


def main(command):
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    OUT.mkdir(parents=True, exist_ok=True)
    backdrop = subprocess.Popen([sys.executable, "-c", BACKDROP])
    problems = []
    try:
        time.sleep(3)
        for mode in ("dark", "light"):
            folder = Path(tempfile.mkdtemp(prefix="window-check-"))
            try:
                problems += run(command, mode, folder)
            finally:
                shutil.rmtree(folder, ignore_errors=True)
    finally:
        theme("light")  # the runner's own setting
        backdrop.kill()
    for problem in problems:
        print(f"::error::{problem}")
    if problems:
        raise SystemExit(1)
    print("No frame showed white.")


if __name__ == "__main__":
    main(sys.argv[1:])
