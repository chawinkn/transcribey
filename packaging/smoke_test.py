"""Install the setup file, test the installed app, and uninstall it. Windows only; run it on a
computer without Transcribey: python packaging/smoke_test.py SETUP.exe [typhoon]
With typhoon, only the download and conversion of that model are tested.
If the test is killed on an elevated computer, delete the value Transcribey.exe under the HKLM key
SOFTWARE\\Policies\\Microsoft\\Edge\\WebView2\\AdditionalBrowserArguments, because it opens a
debugging port. A killed test can also leave the screen's scaling changed, so set it again in the
Windows settings."""

import base64
import ctypes
import http.client
import json
import os
import shutil
import socket
import stat
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from ctypes import wintypes
from pathlib import Path

from check_media import write_speex

PROGRAM = Path(os.environ.get("LOCALAPPDATA", ""), "Programs", "Transcribey")
EXE = PROGRAM / "Transcribey.exe"
DATA = Path(os.environ.get("LOCALAPPDATA", ""), "Transcribey")
SHORTCUT = Path(
    os.environ.get("APPDATA", ""), "Microsoft/Windows/Start Menu/Programs/Transcribey.lnk"
)
URL = "http://127.0.0.1:48765"
TINY = (
    "https://huggingface.co/openai/whisper-tiny/resolve/169d4a4341b33bc18d8881c4b69c2e104e1cc0af/"
)
SILENT = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
SPEECH = (
    "The quick brown fox jumps over the lazy dog. "
    "Today we are testing the transcription of spoken English."
)
# each voice keeps saying a word that the other never says
TALK = [
    ("David", "The elephant walked slowly along the river, looking for fresh green leaves."),
    ("Zira", "My umbrella is bright yellow, and I take it with me when the sky turns grey."),
    ("David", "Later that afternoon, the elephant found a quiet place to rest under the trees."),
    ("Zira", "If the rain stops before dinner, I will leave the umbrella near the front door."),
]
SCALES = (100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 450, 500)
WM_CLOSE, WM_COMMAND, IDYES, IDNO = 0x10, 0x111, 6, 7
WM_SYSCOMMAND, SC_CLOSE = 0x112, 0xF060
EM_SETSEL, EM_REPLACESEL = 0xB1, 0xC2
WM_GETTEXT = 0x0D
WM_QUERYENDSESSION, WM_ENDSESSION, SMTO_ABORTIFHUNG = 0x11, 0x16, 0x2
DEVTOOLS, DEBUG = "http://127.0.0.1:9222/json", "--remote-debugging-port=9222"
POLICY = r"SOFTWARE\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments"
USABLE = (
    'document.title === "Transcribey" && document.querySelector("#modelRows")?.children.length > 0'
)
DIALOG = "#32770"
web = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def step(text):
    print(f"== {text}", flush=True)


def fail(text):
    print(f"FAIL: {text}", flush=True)
    sys.exit(1)


def wait(what, seconds, check, pause=0.5):
    """The first true value of check()."""
    end, seen = time.time() + seconds, None
    while time.time() < end:
        try:
            seen = check()
        except (OSError, ValueError, http.client.HTTPException) as e:  # also a cut-off reply
            seen = None
            error = e
        else:
            error = None
        if seen:
            return seen
        time.sleep(pause)
    fail(f"no {what} after {seconds} s; last seen: {error or seen!r}")


def run(args, seconds, **kw):
    try:
        return subprocess.run(
            args, timeout=seconds, capture_output=True, text=True, errors="replace", **kw
        )
    except subprocess.TimeoutExpired:
        fail(f"{args[0]} did not end within {seconds} s")


def pids():
    out = run(["tasklist", "/FI", "IMAGENAME eq Transcribey.exe", "/FO", "CSV", "/NH"], 30).stdout
    return [int(line.split('","')[1]) for line in out.splitlines() if line.startswith('"')]


def windows():
    """(handle, title, class) of every visible top-level window of the app."""
    user32, mine, found = ctypes.windll.user32, set(pids()), []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        pid = wintypes.DWORD()
        title, kind = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in mine and user32.IsWindowVisible(hwnd):
            user32.GetWindowTextW(hwnd, title, 256)
            user32.GetClassNameW(hwnd, kind, 256)
            found.append((hwnd, title.value, kind.value))
        return True

    user32.EnumWindows(each, 0)
    return found


def app_windows():
    return [h for h, title, kind in windows() if title == "Transcribey" and kind != DIALOG]


def dialogs():
    return [h for h, _, kind in windows() if kind == DIALOG]


def send(hwnd, message, value=0):
    ctypes.windll.user32.PostMessageW(wintypes.HWND(hwnd), message, value, 0)


def api(path, body=None):
    if isinstance(body, dict):
        body = json.dumps(body).encode()
    with web.open(urllib.request.Request(URL + path, data=body), timeout=60) as reply:
        data = reply.read()
    return data.decode("utf-8") if path.startswith("/export") else json.loads(data)


def upload(path):
    before = {r["id"] for r in api("/api/state")["recordings"]}
    api(f"/api/upload?name={path.name}", path.read_bytes())
    return next(r["id"] for r in api("/api/state")["recordings"] if r["id"] not in before)


def transcribe(rid, model="small"):
    reply = api(
        "/api/transcribe",
        {"model": model, "language": "en", "device": "cpu", "prompt": "", "recordings": [rid]},
    )
    if not reply.get("ok"):
        fail(f"transcription did not start: {reply}")


def devtools(url, *calls):
    """The results of DevTools (method, params) calls, sent over one WebSocket of the page."""
    address = urllib.parse.urlsplit(url)
    with socket.create_connection((address.hostname, address.port), timeout=10) as sock:
        reply = sock.makefile("rb")
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall(
            f"GET {address.path} HTTP/1.1\r\nHost: {address.netloc}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n".encode()
        )
        if b" 101 " not in reply.readline():
            raise OSError("no WebSocket")
        while reply.readline().strip():
            pass
        results = []
        for number, (method, params) in enumerate(calls, 1):
            text = json.dumps({"id": number, "method": method, "params": params}).encode()
            size = len(text)
            length = bytes([0x80 | size]) if size < 126 else b"\xfe" + struct.pack(">H", size)
            mask = os.urandom(4)
            body = bytes(b ^ mask[i % 4] for i, b in enumerate(text))
            sock.sendall(b"\x81" + length + mask + body)
            while True:
                head = reply.read(2)
                if len(head) < 2 or head[0] & 0x0F == 8:
                    raise OSError("the WebSocket closed")
                size = head[1] & 0x7F
                if size > 125:
                    size = int.from_bytes(reply.read(2 if size == 126 else 8), "big")
                answer = json.loads(reply.read(size))
                if answer.get("id") == number:
                    break
            if "error" in answer:
                raise OSError(f"{method}: {answer['error']}")
            results.append(answer["result"])
        return results


def page_url():
    """The DevTools WebSocket of the app's page, or None without a page."""
    # Windows is slow to refuse a closed port, which makes the start times coarse
    port = urllib.parse.urlsplit(DEVTOOLS).port
    socket.create_connection(("127.0.0.1", port), timeout=0.05).close()
    with web.open(DEVTOOLS, timeout=5) as reply:
        pages = json.load(reply)
    for found in pages:
        if found["url"].startswith(URL) and found["title"] == "Transcribey":
            return found["webSocketDebuggerUrl"]


def page(expression):
    """The value of a JavaScript expression in the app's page, or None without a page."""
    url = page_url()
    if url:
        params = {"expression": expression, "returnByValue": True}
        return devtools(url, ("Runtime.evaluate", params))[0]["result"].get("value")


def reload_page():
    """The page again, so that it shows what the test did through the API."""
    page("window.stale = true; location.reload()")
    ready = (
        '!window.stale && document.body.classList.contains("ready") && '
        'document.querySelector("#s4:not(.hide)") !== null'
    )
    wait("reloaded page", 30, lambda: page(ready))


def click(selector):
    """Click an element with the mouse. A page may start a second download only after real
    input, which a scripted click is not."""
    point = page(
        f"(() => {{ const e = document.querySelector({json.dumps(selector)}); "
        'e.scrollIntoView({block: "center", behavior: "instant"}); '
        "const r = e.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2; "
        "return e.contains(document.elementFromPoint(x, y)) ? [x, y] : null; })()"
    )
    if not point:
        fail(f"{selector} cannot be clicked: something covers it")
    at = {"x": point[0], "y": point[1]}
    pressed = {**at, "button": "left", "clickCount": 1}
    events = (("mouseMoved", at), ("mousePressed", pressed), ("mouseReleased", pressed))
    calls = [("Input.dispatchMouseEvent", {"type": kind, **event}) for kind, event in events]
    try:
        devtools(page_url(), *calls)
    except TimeoutError:
        pass  # a save dialog can hold up the reply, and the caller waits for that dialog


def usable():
    """Whether the window's page has drawn its data."""
    return page(USABLE)


def allow_debugging(allow):
    """An elevated process, as on a CI runner, takes WebView2 flags from HKLM only."""
    if not ctypes.windll.shell32.IsUserAnAdmin():
        return
    import winreg

    with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, POLICY) as key:
        if allow:
            winreg.SetValueEx(key, EXE.name, 0, winreg.REG_SZ, DEBUG)
        else:
            winreg.DeleteValue(key, EXE.name)


def start(env=()):
    """The running app, once its window is usable, and the seconds that took."""
    env = {**os.environ, "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": DEBUG, **dict(env)}
    began = time.monotonic()
    # no console and no standard streams, as when started from the Start menu
    app = subprocess.Popen([str(EXE)], env=env, creationflags=subprocess.DETACHED_PROCESS)
    wait("usable window", 90, usable, pause=0.05)
    seconds = time.monotonic() - began
    print(f"usable after {seconds:.2f} s", flush=True)
    wait("window titled Transcribey", 30, app_windows)
    return app, seconds


def ended(app):
    return app.poll() is not None and not pids()


def quiet_end(app):
    """The app ends, and asks nothing on the way."""

    def check():
        if dialogs():
            fail("a question appeared")
        return ended(app)

    wait("end of every Transcribey.exe", 60, check)


def close(app):
    send(app_windows()[0], WM_CLOSE)
    quiet_end(app)


def ask_window(hwnd, message, value=0):
    """Send a message and wait for the window's answer; (answered, result)."""
    result = ctypes.c_size_t()
    answered = ctypes.windll.user32.SendMessageTimeoutW(
        wintypes.HWND(hwnd), message, value, 0, SMTO_ABORTIFHUNG, 10_000, ctypes.byref(result)
    )
    return bool(answered), result.value


def stays_open(app, after):
    time.sleep(3)
    if app.poll() is not None or not app_windows():
        fail(f"{after} closed the app")


def answer_close(main, answer, message=WM_CLOSE, value=0):
    """Ask the window to close while a transcription runs, and answer the question."""
    if not api("/api/status")["running"]:
        fail("the transcription ended before the window could be closed")
    send(main, message, value)
    question = wait("question", 30, dialogs)[0]
    send(question, WM_COMMAND, answer)
    wait("closed question", 30, lambda: not dialogs())


def ask_log_off(main):
    answer = ask_window(main, WM_QUERYENDSESSION)
    if not all(answer) or dialogs():
        fail(f"the app held up the log-off: answered and result {answer}, {windows()}")
    if not api("/api/status")["running"]:
        fail("the transcription ended before the log-off")


def type_in_first_line(word):
    typed = page(
        '(() => { const t = document.querySelector("#list textarea"); '
        f"t.value += {json.dumps(' ' + word)}; "
        't.dispatchEvent(new Event("input")); return true; })()'
    )
    if not typed:
        fail("there is no line to edit")


def window_rect(hwnd):
    rect = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def ask_unsaved(main):
    send(main, WM_CLOSE)
    return wait("question about unsaved edits", 30, dialogs)[0]


def close_unsaved(app, log_off=False):
    """A read-only project file makes every save fail, and the app then asks before it closes."""
    project = DATA / "project.json"
    os.chmod(project, stat.S_IREAD)
    try:
        type_in_first_line("x")
        failed = 'document.querySelector("#saveState").dataset.state === "error"'
        wait("failed save", 30, lambda: page(failed))
        main = app_windows()[0]
        before = window_rect(main)
        send(ask_unsaved(main), WM_COMMAND, IDNO)
        wait("closed question", 30, lambda: not dialogs())
        stays_open(app, "answering No")
        if window_rect(main) != before:
            fail(f"the window moved from {before} to {window_rect(main)}")
        question = ask_unsaved(main)
        if log_off:
            answer = ask_window(main, WM_QUERYENDSESSION)
            if not all(answer):
                fail(f"the app held up the log-off: answered and result {answer}, {windows()}")
            ask_window(main, WM_ENDSESSION, 1)  # the app may end before it answers
        else:
            send(question, WM_COMMAND, IDYES)

        def check():
            if set(dialogs()) - {question}:
                fail("a second question appeared")
            return ended(app)

        wait("end of every Transcribey.exe", 60, check)
    finally:
        os.chmod(project, stat.S_IREAD | stat.S_IWRITE)


def reopen_at_once(app):
    """Start the app again while the closed copy is still saving."""
    word = "marmalade"
    type_in_first_line(word)
    send(app_windows()[0], WM_CLOSE)
    new, _ = start()
    # the hidden page of the old copy answers until that copy ends
    wait("end of the old copy", 60, lambda: app.poll() is not None)
    wait("usable window of the new copy", 90, usable)
    wait("window of the new copy", 30, app_windows)
    if new.poll() is not None or len(app_windows()) != 1 or dialogs():
        fail(f"expected one window of the new copy, exit {new.poll()}, saw {windows()}")
    lines = api("/api/state")["lines"]
    if not any(word in line["text"] for line in lines):
        fail(f"the edit made just before closing is lost: {[line['text'] for line in lines]}")
    close(new)


def window_text(hwnd):
    text = ctypes.create_unicode_buffer(1024)
    ctypes.windll.user32.SendMessageW(wintypes.HWND(hwnd), WM_GETTEXT, len(text), text)
    return text.value


def box_text(box):
    """The text of a message box."""
    user32, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        kind = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(wintypes.HWND(hwnd), kind, 256)
        if kind.value == "Static":
            found.append(window_text(hwnd))
        return True

    user32.EnumChildWindows(wintypes.HWND(box), each, 0)
    return " ".join(found)


def refused_start(words, while_open=None):
    """Start the app on a data folder that it can't use; the text of its message."""
    app = subprocess.Popen([str(EXE)], creationflags=subprocess.DETACHED_PROCESS)
    box = wait("message about the data folder", 60, dialogs)[0]
    text = box_text(box)
    if words not in text or app_windows():
        fail(f"expected only a message with {words!r}, saw {text!r}, {windows()}")
    if while_open:
        while_open()
    send(box, WM_CLOSE)
    wait("end of every Transcribey.exe", 60, lambda: ended(app))
    return text


def start_beside_the_message():
    second = run([str(EXE)], 12)  # less than the app waits for a copy that it can't show
    if second.returncode or len(dialogs()) != 1:
        fail(f"expected one message, saw {windows()}; second start: exit {second.returncode}")


def folder_in_use():
    """Another program holds the lock of the data folder."""
    import msvcrt

    fd = os.open(DATA / "transcribey.lock", os.O_RDWR | os.O_CREAT)
    try:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        try:
            text = refused_start("already using", start_beside_the_message)
            if "--data" in text:
                fail(f"the message names an option that the app does not have: {text!r}")
        finally:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)


def file_in_use(name):
    """Another program has a file of the data folder open and shares it with nobody."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    # GENERIC_READ, no sharing, OPEN_EXISTING
    handle = kernel32.CreateFileW(str(DATA / name), 0x80000000, 0, None, 3, 0, None)
    if handle == wintypes.HANDLE(-1).value:  # INVALID_HANDLE_VALUE
        fail(f"{name} could not be opened: error {ctypes.get_last_error()}")
    try:
        refused_start(name)
    finally:
        kernel32.CloseHandle(handle)


def screenshot(path):
    script = (
        "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
        "$s = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
        "$i = New-Object System.Drawing.Bitmap $s.Width, $s.Height; "
        "[System.Drawing.Graphics]::FromImage($i).CopyFromScreen("
        "$s.Location, [System.Drawing.Point]::Empty, $s.Size); "
        "$i.Save($env:PNG)"
    )
    shot = run(
        ["powershell", "-NoProfile", "-Command", script], 60, env={**os.environ, "PNG": str(path)}
    )
    if shot.returncode:
        print(f"no screenshot: {shot.stderr[-500:]}", flush=True)


def say(path, turns):
    """A WAV file of (part of a voice's name, or "" for the default voice; text) turns."""
    script = (
        "$ErrorActionPreference = 'Stop'; Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$names = $s.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name }; "
        "'voices: ' + ($names -join ', '); "
        "$s.SetOutputToWaveFile($env:WAV); "
        "foreach ($turn in ($env:TURNS | ConvertFrom-Json)) { "
        "if ($turn[0]) { $s.SelectVoice(@($names -like ('*' + $turn[0] + '*'))[0]) }; "
        "$s.Speak($turn[1]) }; $s.Dispose()"
    )
    made = run(
        ["powershell", "-NoProfile", "-Command", script],
        60,
        env={**os.environ, "WAV": str(path), "TURNS": json.dumps(turns)},
    )
    if made.returncode or not path.is_file():
        fail(f"no speech file: {made.stderr}")
    return made.stdout.strip()


def installed(name):
    item = api("/api/installs")["items"][name]
    if item["phase"] in ("error", "cancelled"):
        fail(f"download of {name}: {item}")
    return item["phase"] == "done"


def finished():
    status = api("/api/status")
    if status["running"]:
        return None
    if status["phase"] != "done":
        fail(f"transcription: {status}")
    return True


def put_nvidia_files():
    shutil.copytree(Path(os.environ["NVIDIA_FILES"], "nvidia"), DATA / "nvidia")
    if api("/api/state")["env"]["nvidia"]["state"] != "installed":
        fail("the app does not see the NVIDIA files")


def nvidia_files(rid):
    """With the files of check_nvidia.py in place, the engine's process loads them, and the app
    can still delete them. NVIDIA_FILES names the data folder that holds them."""
    if not os.environ.get("NVIDIA_FILES"):
        return
    step("NVIDIA files")
    offer = api("/api/state")["env"]["nvidia"]["state"]
    if offer:
        fail(f"a computer without a card is offered the NVIDIA files: {offer!r}")
    put_nvidia_files()
    transcribe(rid)
    wait("finished transcription", 600, finished)
    held = run(["tasklist", "/m", "cublas64_12.dll"], 60).stdout
    if "Transcribey.exe" not in held:
        fail(f"the app did not load the NVIDIA files: {held}")
    reply = api("/api/install/remove", {"name": "nvidia"})
    left = [p.name for p in (DATA / "nvidia", *DATA.glob(".part-*")) if p.exists()]
    if not reply.get("ok") or left:
        fail(f"the NVIDIA files were not deleted: {reply}, {left}")


def split_speakers(tmp):
    clip = tmp / "talk.wav"
    print(say(clip, TALK), flush=True)
    with wave.open(str(clip)) as w:
        length = w.getnframes() / w.getframerate()
    if length < 20:
        fail(f"the two-voice clip is only {length:.1f} s long")
    api("/api/install", {"name": "diarizer"})
    wait("installed speaker splitting", 600, lambda: installed("diarizer"))
    rid = upload(clip)
    reply = api("/api/recording", {"id": rid, "split": True})
    if not reply.get("ok"):
        fail(f"speaker splitting was not switched on: {reply}")
    transcribe(rid)
    wait("finished transcription", 600, finished)
    lines = [line for line in api("/api/state")["lines"] if line["rec"] == rid]
    for line in lines:
        print(f"{line['spk']}: {line['text']}", flush=True)
    first, second = (
        {line["spk"] for line in lines if word in line["text"].lower()}
        for word in ("elephant", "umbrella")
    )
    if not first or not second or first & second:
        fail(f"the two voices are not told apart: {first} and {second}")


def speex(tmp):
    clip = tmp / "speex.ogg"
    write_speex(clip)
    rid = upload(clip)
    length = next(r["duration"] for r in api("/api/state")["recordings"] if r["id"] == rid)
    if length is None or abs(length - 3) > 0.1:
        fail(f"the 3 s Speex file has the length {length}")
    reply = api("/api/recording/remove", {"id": rid})
    if not reply.get("ok"):
        fail(f"the Speex recording was not removed: {reply}")


def screen_source():
    """The adapter and source of the first screen, as DisplayConfig names them, or None."""
    user32 = ctypes.windll.user32
    paths, modes = wintypes.UINT(), wintypes.UINT()
    only_active = 2
    user32.GetDisplayConfigBufferSizes(only_active, ctypes.byref(paths), ctypes.byref(modes))
    path = ctypes.create_string_buffer(72 * paths.value)
    mode = ctypes.create_string_buffer(64 * modes.value)
    failed = user32.QueryDisplayConfig(
        only_active, ctypes.byref(paths), path, ctypes.byref(modes), mode, None
    )
    return None if failed or not paths.value else path.raw[:12]


def scaling(percent=None):
    """The screen's scaling in percent, after setting it to `percent` if given; None when that
    cannot be told or set."""
    user32, source = ctypes.windll.user32, screen_source()
    if not source:
        return None
    # undocumented requests of the Settings app: -3 reads the scaling and -4 sets it, both in
    # steps from the recommended one
    got = ctypes.create_string_buffer(struct.pack("<iI", -3, 32) + source, 32)
    if user32.DisplayConfigGetDeviceInfo(got):
        return None
    lowest, current, highest = struct.unpack_from("<3i", got, 20)
    if percent is None:
        return SCALES[current - lowest]
    wanted = SCALES.index(percent) + lowest
    if not lowest <= wanted <= highest:
        return None
    request = struct.pack("<iI", -4, 24) + source + struct.pack("<i", wanted)
    if user32.DisplayConfigSetDeviceInfo(ctypes.create_string_buffer(request, 24)):
        return None
    return scaling()


def set_screen(width, height, percent):
    """Whether the screen now has this size and scaling."""
    user32 = ctypes.windll.user32
    mode = ctypes.create_string_buffer(220)  # DEVMODEW
    struct.pack_into("<H", mode, 68, 220)  # dmSize
    done = user32.EnumDisplaySettingsW(None, -1, mode)
    struct.pack_into("<I", mode, 72, 0x80000 | 0x100000)  # dmFields: width and height
    struct.pack_into("<2I", mode, 172, width, height)
    done = done and not user32.ChangeDisplaySettingsW(mode, 0) and scaling(percent) == percent
    if done:
        time.sleep(3)  # the desktop and its taskbar settle after a change
        return True
    text = f"NOT TESTED: this screen cannot do {width}x{height} at {percent}%"
    if os.environ.get("GITHUB_ACTIONS"):
        fail(text)  # a run there must not pass without the check
    print(text, flush=True)
    return False


def restore_screen(percent):
    """The resolution first, because a test's resolution may not support the scaling."""
    ctypes.windll.user32.ChangeDisplaySettingsW(None, 0)
    time.sleep(3)
    if percent and scaling() != percent:
        scaling(percent)
        time.sleep(3)


def check_window(case):
    """The window is inside the screen's working area, and centered in it."""
    user32, hwnd = ctypes.windll.user32, wintypes.HWND(app_windows()[0])
    window, area = wintypes.RECT(), wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(window))
    user32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)  # SPI_GETWORKAREA
    shown, space = ((r.left, r.top, r.right, r.bottom) for r in (window, area))
    print(
        f"window {case}: {shown} in work area {space}, {user32.GetDpiForWindow(hwnd)} DPI",
        flush=True,
    )
    left, top = window.left - area.left, window.top - area.top
    right, bottom = area.right - window.right, area.bottom - window.bottom
    if min(left, top, right, bottom) < 0 or abs(left - right) > 1 or abs(top - bottom) > 1:
        fail(f"the window {case} does not fit the work area, or is not centered in it")


def dialog_field(dialog):
    """The file name field of a save dialog, or None."""
    user32, found = ctypes.windll.user32, []
    user32.GetAncestor.restype = wintypes.HWND

    def kind(hwnd):
        name = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(wintypes.HWND(hwnd), name, 256)
        return name.value

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        parent = user32.GetAncestor(wintypes.HWND(hwnd), 1)  # GA_PARENT
        shown = user32.IsWindowVisible(hwnd)
        if shown and kind(hwnd) == "Edit" and kind(parent) == "ComboBox":
            found.append(hwnd)
        return True

    user32.EnumChildWindows(wintypes.HWND(dialog), each, 0)
    return found[0] if found else None


def save_export(target):
    """Save an export through the page's link and the window's own dialog."""
    path = f"/export{target.suffix}"
    expected = api(path).encode()
    click(f'a[href="{path}"]')
    dialog = wait("save dialog", 30, dialogs)[0]
    field = wintypes.HWND(wait("file name field", 30, lambda: dialog_field(dialog)))
    # typed over the default name, because the dialog ignores a text that is only set
    ctypes.windll.user32.SendMessageW(field, EM_SETSEL, 0, -1)
    ctypes.windll.user32.SendMessageW(field, EM_REPLACESEL, 0, ctypes.c_wchar_p(str(target)))
    send(dialog, WM_COMMAND, 1)  # IDOK, the Save button
    wait("closed save dialog", 30, lambda: not dialogs())
    wait(f"saved {path}", 30, lambda: target.is_file() and target.read_bytes() == expected)


def install(setup, tmp):
    step("install")
    log = tmp / "setup.log"
    result = run([str(setup), *SILENT, "/SP-", f"/LOG={log}"], 600)
    if result.returncode:
        print(log.read_text(errors="replace")[-3000:] if log.exists() else "no log")
        fail(f"setup exited with {result.returncode}")
    for path in (EXE, SHORTCUT):
        if not path.is_file():
            fail(f"{path} is missing")
    unwanted = [
        str(p)
        for p in PROGRAM.rglob("*")
        if (name := p.name.lower()).startswith(("cublas", "cudnn", "cudart", "nvidia"))
        or any(word in name for word in ("sherpa", "nemotron", "onnxruntime", "x264", "x265"))
        or name in ("model.bin", "model.onnx")
    ]
    if unwanted:
        fail(f"files that the app must not hold: {', '.join(unwanted)}")
    program = EXE.read_bytes()
    header = struct.unpack_from("<I", program, 0x3C)[0]
    subsystem = struct.unpack_from("<H", program, header + 92)[0]
    if subsystem != 2:
        fail(f"{EXE.name} is not a GUI program: subsystem {subsystem}")
    lines = log.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    mode = [s for s in lines if "user privileges" in s.lower() or "install mode" in s.lower()]
    print("\n".join(mode), flush=True)
    if not any("Administrative install mode: No" in s for s in mode):
        fail("setup did not install for the current user only")


def start_over(speech):
    """Start over while another program holds an audio copy open."""
    app, _ = start()
    nvidia = bool(os.environ.get("NVIDIA_FILES"))
    if nvidia:
        put_nvidia_files()
    held = api("/api/state")["recordings"][0]["file"]
    later = DATA / "delete-later.json"
    with open(DATA / "audio" / held, "rb"):  # Windows then refuses to delete it
        reply = api("/api/reset", {})
        if "left" not in reply or not later.is_file() or held not in json.loads(later.read_bytes()):
            fail(f"the held audio copy {held} is not noted for later: {reply}")
        state = api("/api/state")
        if state["recordings"]:
            fail(f"recordings are left: {state['recordings']}")
        if nvidia and state["env"]["nvidia"]["state"] != "installed":
            fail(f"the NVIDIA files are gone: {state['env']['nvidia']}")
        small = next(m for m in state["env"]["models"] if m["name"] == "small")
        if small["state"] != "installed":
            fail(f"the model did not stay: {small}")
    upload(speech)
    new = api("/api/state")["recordings"][0]["file"]
    if new == held:
        fail(f"the new audio copy took the name of the held one: {held}")
    close(app)


def refusal(path, body):
    """What the app says to a request that it refuses."""
    try:
        reply = api(path, body)
    except urllib.error.HTTPError as e:
        reply = json.loads(e.read())
    return reply.get("error") or fail(f"{path} was not refused: {reply}")


def delete_with_the_page(button, words):
    """Click a delete button, check the question, and confirm it."""
    wait(f"delete button {button}", 30, lambda: page(f"!!document.querySelector({button!r})"))
    click(button)
    question = (
        'document.querySelector("#dlg").open && document.querySelector("#dlgMsg").textContent'
    )
    asked = wait("question before the delete", 30, lambda: page(question))
    print(asked, flush=True)
    if words not in asked:
        fail(f"the question does not say {words!r}")
    click("#dlgOk")


def delete_downloads():
    """Speaker splitting, and the model in use after a transcription with it."""
    app, _ = start()
    rid = api("/api/state")["recordings"][0]["id"]
    transcribe(rid)  # the model is now loaded, and idle afterwards
    wait("finished transcription", 600, finished)
    api("/api/recording", {"id": rid, "split": True})
    reload_page()
    splitting = DATA / "diarizer"
    with open(next((splitting / "bin").glob("*.exe")), "rb"):  # Windows then keeps the folder
        said = refusal("/api/install/remove", {"name": "diarizer"})
    print(said, flush=True)
    if "Close Transcribey" not in said or api("/api/state")["env"]["diarizer"]["state"] != (
        "installed"
    ):
        fail(f"an open program file: {said!r}, {api('/api/state')['env']['diarizer']}")

    delete_with_the_page("[data-split] .trash", "need the download again")
    offer = 'document.querySelector("[data-split] button")?.textContent'
    wait(
        "offer to download speaker splitting",
        60,
        lambda: (page(offer) or "").startswith("Download speaker splitting"),
    )
    left = [p.name for p in (splitting, *DATA.glob(".part-*")) if p.exists()]
    if left:
        fail(f"speaker splitting was not deleted: {left}")
    api("/api/recording", {"id": rid, "split": False})
    reload_page()

    model = DATA / "models" / "small"
    delete_with_the_page('.mrow[data-name="small"] .trash', "No speech model is left")
    none = (
        'document.querySelector("#goNeed").textContent === "Download a speech model first." '
        '&& document.querySelector("#go").disabled && !document.querySelector(".mrow.on")'
    )
    wait("page without a model", 60, lambda: page(none))
    left = [p.name for p in (model, *(DATA / "models").glob(".part-*")) if p.exists()]
    states = {m["name"]: m["state"] for m in api("/api/state")["env"]["models"]}
    if left or set(states.values()) != {"missing"}:
        fail(f"the model in use was not deleted: {left}, {states}")
    said = refusal("/api/transcribe", {"recordings": [rid], "model": "small"})
    if "Whisper Small is not downloaded" not in said:
        fail(f"transcribing without a model: {said!r}")
    close(app)

    app, _ = start()
    wait("page without a model after a restart", 60, lambda: page(none))
    api("/api/install", {"name": "small"})
    wait("downloaded model again", 600, lambda: installed("small"))
    transcribe(rid)
    wait("finished transcription", 600, finished)
    api("/api/install", {"name": "diarizer"})
    wait("installed speaker splitting again", 600, lambda: installed("diarizer"))
    close(app)


def data_files():
    """(size, modification time) of each file in the data folder, but the browser's cache."""
    found = {}
    for path in DATA.rglob("*"):
        name = path.relative_to(DATA)
        if name.parts[0] != "window" and path.is_file():
            info = path.stat()
            found[name.as_posix()] = info.st_size, info.st_mtime_ns
    return found


def uninstall():
    step("uninstall")
    before = data_files()
    if "project.json" not in before or not any(name.startswith("audio/") for name in before):
        fail(f"no project and audio to keep: {sorted(before)}")
    print(f"data folder: {', '.join(sorted(p.name for p in DATA.iterdir()))}", flush=True)
    run([str(PROGRAM / "unins000.exe"), *SILENT], 300)
    wait("removal of the program folder", 120, lambda: not PROGRAM.exists())
    wait("removal of the shortcut", 30, lambda: not SHORTCUT.exists())
    after = data_files()
    changed = sorted(n for n in before.keys() | after.keys() if before.get(n) != after.get(n))
    if changed:
        fail(f"uninstalling changed the data folder: {', '.join(changed)}")


def test_conversion(setup, tmp):
    """The model that the app converts itself: several GB to download, and as much memory."""
    install(setup, tmp)
    step("start")
    app, _ = start()
    speech = tmp / "speech.wav"
    say(speech, [("", SPEECH)])
    rid = upload(speech)

    step("download and convert Typhoon")
    converting = False

    def converted():
        nonlocal converting
        done = installed("typhoon")
        converting |= api("/api/installs")["items"]["typhoon"]["phase"] == "converting"
        return done

    api("/api/install", {"name": "typhoon"})
    wait("converted model", 1800, converted, pause=2)
    if not converting:
        fail("the model was never converting")
    model = next(m for m in api("/api/state")["env"]["models"] if m["name"] == "typhoon")
    if model["state"] != "installed":
        fail(f"the model is not installed: {model}")

    step("transcribe with Typhoon")
    transcribe(rid, "typhoon")
    wait("finished transcription", 900, finished, pause=2)
    close(app)
    uninstall()


def test(setup, tmp, shot, percent):
    install(setup, tmp)
    step("first start: the window shows the page")
    app, first = start()
    state = api("/api/state")
    if not state["env"]["engine"]:
        fail(f"the speech engine is missing: {state['env']}")
    note = page('document.querySelector("#envBox").textContent') or ""
    if "pip install" in note or "This app uses the processor" not in note:
        fail(f"wrong note about the graphics card: {note!r}")
    ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(app_windows()[0]))
    time.sleep(1)  # the screen is painted a moment after the page is drawn
    screenshot(shot)
    check_window("on the default screen")

    step("second copy")
    run([str(EXE)], 60)
    if len(app_windows()) != 1 or app.poll() is not None:
        fail(f"expected one window of the first copy, saw {windows()}")

    step("transcribe")
    speech = tmp / "speech.wav"
    say(speech, [("", SPEECH)])
    rid = upload(speech)
    api("/api/install", {"name": "small"})
    wait("downloaded model", 600, lambda: installed("small"))
    transcribe(rid)
    wait("finished transcription", 600, finished)
    text = api("/export.txt").lower()
    if not all(word in text for word in ("fox", "dog", "english")):
        fail(f"unexpected transcript: {text!r}")

    nvidia_files(rid)

    step("save exports")
    reload_page()
    for kind in ("txt", "srt"):  # a second save in one window can fail on its own
        save_export(tmp / f"saved.{kind}")

    step("Speex")
    speex(tmp)

    step("split speakers")
    split_speakers(tmp)

    step("convert")
    source, converted = tmp / "tiny", tmp / "converted"
    source.mkdir()
    for name in (
        "config.json",
        "generation_config.json",
        "preprocessor_config.json",
        "tokenizer.json",
        "model.safetensors",
    ):
        with web.open(TINY + name, timeout=60) as reply:
            (source / name).write_bytes(reply.read())
    result = run([str(EXE), "--convert", str(source), str(converted)], 300)
    if result.returncode or not (converted / "model.bin").is_file():
        fail(f"conversion: exit {result.returncode}: {result.stderr[-2000:]}")
    result = run([str(EXE), "--convert", str(tmp / "missing"), str(tmp / "out")], 60)
    if not result.returncode or "Error" not in result.stderr:
        fail(f"a missing folder gave exit {result.returncode}: {result.stderr[-2000:]!r}")

    step("close while a transcription runs")
    long = tmp / "long.wav"
    with wave.open(str(speech)) as once, wave.open(str(long), "wb") as many:
        many.setparams(once.getparams())
        many.writeframes(once.readframes(once.getnframes()) * 100)
    long_rid = upload(long)
    transcribe(long_rid)
    kept = {r["id"] for r in api("/api/state")["recordings"]}
    main = app_windows()[0]
    answer_close(main, IDNO)
    stays_open(app, "answering No")
    answer_close(main, IDYES)

    step("no process is left")
    wait("end of every Transcribey.exe", 60, lambda: ended(app))

    step("open again, offline")
    nowhere = "http://127.0.0.1:9"  # nothing listens here, so every download of the app fails
    fits = set_screen(1366, 768, 100)
    app, seconds = start({"HTTP_PROXY": nowhere, "HTTPS_PROXY": nowhere})
    times = [seconds]
    if fits:
        check_window("at 1366x768, 100%")
    state = api("/api/state")
    found = {r["id"] for r in state["recordings"]}
    if found != kept:
        fail(f"expected the recordings {kept}, found {found}")
    small = next(m for m in state["env"]["models"] if m["name"] == "small")
    if small["state"] != "installed":
        fail(f"the model did not stay: {small}")
    downloads = api("/api/installs")["items"]
    if downloads:
        fail(f"a download started: {downloads}")
    transcribe(rid)
    wait("finished transcription", 600, finished)
    close(app)

    step("start and close again")
    fits = set_screen(1920, 1080, 150)
    app, seconds = start()
    times.append(seconds)
    if fits:
        check_window("at 1920x1080, 150%")
    close(app)
    restore_screen(percent)

    step("close and open again at once")
    app, _ = start()
    reopen_at_once(app)

    step("data folder in use by another program")
    folder_in_use()

    step("data file that another program keeps to itself")
    project = DATA / "project.json"
    content = project.read_bytes()
    for name in (project.name, "transcribey.lock"):
        file_in_use(name)
    if project.read_bytes() != content or list(DATA.glob("project.broken-*.json")):
        fail("the project file was changed or set aside")

    step("close with an unsaved edit")
    app, seconds = start()
    times.append(seconds)
    close_unsaved(app)

    step("log off with an unsaved edit")
    app, seconds = start()
    times.append(seconds)
    close_unsaved(app, log_off=True)

    step("log off while a transcription runs")
    app, seconds = start()
    times.append(seconds)
    transcribe(long_rid)
    main = app_windows()[0]
    ask_log_off(main)
    ask_window(main, WM_ENDSESSION, 0)  # another program cancels the log-off
    stays_open(app, "a cancelled log-off")
    answer_close(main, IDNO, WM_SYSCOMMAND, SC_CLOSE)  # the close button of the title bar
    ask_log_off(main)
    ask_window(main, WM_ENDSESSION, 1)  # the app may end before it answers
    quiet_end(app)

    print(
        f"seconds until usable: first start {first:.2f}; later starts "
        f"{', '.join(f'{t:.2f}' for t in times)}; median {statistics.median(times):.2f}",
        flush=True,
    )

    step("start over with everything in place")
    start_over(speech)

    step("delete speaker splitting and the model in use")
    delete_downloads()

    uninstall()


def main():
    if len(sys.argv) < 2 or sys.argv[2:] not in ([], ["typhoon"]):
        sys.exit(__doc__)
    # physical pixels, on every screen
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    if PROGRAM.exists() or DATA.exists() or pids():
        fail(f"Transcribey is already on this computer ({PROGRAM}, {DATA})")
    setup = Path(sys.argv[1]).resolve()
    shot = setup.parent / "window.png"
    percent = scaling()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp).resolve()  # without short names, which a save dialog may not take
        try:
            allow_debugging(True)
            if sys.argv[2:]:
                test_conversion(setup, tmp)
            else:
                test(setup, tmp, shot, percent)
        except BaseException:
            print(f"windows: {windows()}; processes: {pids()}", flush=True)
            if not shot.exists():
                screenshot(shot)
            run(["taskkill", "/F", "/T", "/IM", "Transcribey.exe"], 30)
            raise
        finally:
            allow_debugging(False)
            restore_screen(percent)
    print("All steps passed.")


if __name__ == "__main__":
    main()
