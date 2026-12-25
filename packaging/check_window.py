"""Capture the app's window from the screen while it starts in dark mode, is resized, maximized,
and restored, and loses its graphics process, and fail when a frame shows white. Windows only:
python packaging/check_window.py COMMAND... with the command that starts the app. The captures go
to dist/window-check. The Windows theme is dark during the check, and restored afterward."""

import ctypes
import json
import os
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
LIGHT_THEME = "AppsUseLightTheme"
WHITE_LIMIT = 0.05  # of the window's pixels; the dark page's white text stays under 2%
SHRINK = 2  # capture at half size
# a maximized window stays visible behind it, so no frame holds the desktop's own colors
BACKDROP = (
    "import tkinter; root = tkinter.Tk(); root.configure(bg='#ff00ff'); "
    "root.attributes('-fullscreen', True); root.mainloop()"
)
WHITE = bytes(int(v >= 235) for v in range(256))
TEXT = bytes(int(v >= 120) for v in range(256))

user32 = ctypes.WinDLL("user32")
gdi32 = ctypes.WinDLL("gdi32")
INT, HANDLE = ctypes.c_int, wintypes.HANDLE
# handles are cut off without these
user32.FindWindowExW.restype = user32.GetDC.restype = HANDLE
user32.FindWindowExW.argtypes = [HANDLE, HANDLE, wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.ReleaseDC.argtypes = [HANDLE, HANDLE]
gdi32.CreateCompatibleDC.restype = gdi32.CreateDIBSection.restype = HANDLE
gdi32.SelectObject.restype = HANDLE
gdi32.CreateCompatibleDC.argtypes = gdi32.DeleteObject.argtypes = [HANDLE]
gdi32.DeleteDC.argtypes = [HANDLE]
gdi32.CreateDIBSection.argtypes = [HANDLE, ctypes.c_void_p, INT, ctypes.c_void_p, HANDLE, INT]
gdi32.SelectObject.argtypes = [HANDLE, HANDLE]
gdi32.SetStretchBltMode.argtypes = [HANDLE, INT]
gdi32.StretchBlt.argtypes = [HANDLE, *[INT] * 4, HANDLE, *[INT] * 4, wintypes.DWORD]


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

    def save(self, path):
        rgb = bytearray(self.width * self.height * 3)
        for channel in range(3):
            rgb[channel::3] = self.pixels[2 - channel :: 4]
        row = self.width * 3
        lines = b"".join(b"\0" + rgb[y * row : (y + 1) * row] for y in range(self.height))
        size = self.width.to_bytes(4, "big") + self.height.to_bytes(4, "big")
        png = b"\x89PNG\r\n\x1a\n"
        for kind, data in (
            (b"IHDR", size + b"\x08\x02\0\0\0"),
            (b"IDAT", zlib.compress(lines)),
            (b"IEND", b""),
        ):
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

    def problems(self):
        if not self.frames:
            return [f"{self.name}: no frame was captured"]
        self.worst_frame.save(OUT / f"{self.name}-worst.png")
        self.last.save(OUT / f"{self.name}-last.png")
        print(f"{self.name}: {self.frames} frames, at most {self.worst:.1%} white", flush=True)
        if self.worst > WHITE_LIMIT:
            return [f"{self.name}: a frame was {self.worst:.0%} white"]
        return []


def light_theme(value=None, *, write=False):
    """The Windows setting, or None when it is unset; with `write`, set it to `value`."""
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, THEMES) as key:
        if not write:
            try:
                return winreg.QueryValueEx(key, LIGHT_THEME)[0]
            except FileNotFoundError:
                return None
        if value is None:
            winreg.DeleteValue(key, LIGHT_THEME)
        else:
            winreg.SetValueEx(key, LIGHT_THEME, 0, winreg.REG_DWORD, value)
    # what Windows sends to every window when the user changes the setting
    user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "ImmersiveColorSet", 2, 2000, None)


def find_window(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        hwnd = user32.FindWindowExW(None, None, None, "Transcribey")
        while hwnd:
            kind = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(wintypes.HWND(hwnd), kind, 256)
            if kind.value.startswith("WindowsForms") and user32.IsWindowVisible(hwnd):
                return hwnd
            hwnd = user32.FindWindowExW(None, hwnd, None, "Transcribey")
        time.sleep(0.002)
    raise SystemExit("FAIL: the app showed no window")


def graphics_processes(folder):
    """The process IDs of this app's WebView2 graphics processes."""
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='msedgewebview2.exe'\" | "
        "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
    )
    found = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=60
    )
    processes = json.loads(found.stdout or "[]")
    processes = processes if isinstance(processes, list) else [processes]
    return {
        p["ProcessId"]
        for p in processes
        if "--type=gpu-process" in (p["CommandLine"] or "") and folder.name in p["CommandLine"]
    }


def check(hwnd, start, folder):
    """The problems of one run of the app, whose window has just appeared."""
    user32.SetForegroundWindow(hwnd)
    start.watch(hwnd, 10)
    problems = start.problems()
    if not start.frames or start.last.share(TEXT) > 0.3:
        problems.append("start: the page did not turn dark, so the check proves nothing")

    resize = Phase("resize")
    for width, height in ((500, 420), (1000, 720), (640, 700), (980, 450), (520, 430)) * 4:
        # SWP_ASYNCWINDOWPOS | SWP_NOZORDER
        user32.SetWindowPos(hwnd, None, 0, 0, width, height, 0x4004)
        resize.watch(hwnd, 0.25)
    problems += resize.problems()

    maximize = Phase("maximize-restore")
    for show in (3, 9, 3, 9, 6, 9, 3, 6, 9, 9):  # maximize, restore, minimize
        user32.ShowWindowAsync(hwnd, show)
        maximize.watch(hwnd, 0.7)
    problems += maximize.problems()

    old = graphics_processes(folder)
    if not old:
        problems.append("gpu: the graphics process was not found")
    gpu = Phase("gpu-restart")
    for pid in old:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], check=False)
    gpu.watch(hwnd, 5)
    user32.ShowWindowAsync(hwnd, 3)
    gpu.watch(hwnd, 3)
    problems += gpu.problems()
    new = graphics_processes(folder)
    text = gpu.last.share(TEXT) if gpu.frames else 0
    print(f"gpu: processes {old} then {new}; {text:.2%} of the last frame is text")
    if not new - old:
        problems.append("gpu: no new graphics process started")
    if text < 0.003:
        problems.append("gpu: the page stayed blank after the graphics process stopped")
    return problems


def main(command):
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    OUT.mkdir(parents=True, exist_ok=True)
    theme = light_theme()
    backdrop = subprocess.Popen([sys.executable, "-c", BACKDROP])
    try:
        light_theme(0, write=True)
        time.sleep(3)
        # WebView2 can hold files for a moment after it is killed
        with tempfile.TemporaryDirectory(prefix="window-check-", ignore_cleanup_errors=True) as tmp:
            start = Phase("start")
            app = subprocess.Popen(command, env=dict(os.environ, LOCALAPPDATA=tmp))
            try:
                problems = check(find_window(90), start, Path(tmp))
            finally:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(app.pid)], capture_output=True)
                app.wait(30)
                time.sleep(2)
    finally:
        light_theme(theme, write=True)
        backdrop.kill()
    for problem in problems:
        print(f"::error::{problem}")
    if problems:
        raise SystemExit(1)
    print("No frame showed white.")


if __name__ == "__main__":
    main(sys.argv[1:])
