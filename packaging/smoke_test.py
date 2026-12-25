"""Install the setup file, test the installed app, and uninstall it. Windows only; run it on a
computer without Transcribey: python packaging/smoke_test.py SETUP.exe
If the test is killed on an elevated computer, delete the value Transcribey.exe under the HKLM key
SOFTWARE\\Policies\\Microsoft\\Edge\\WebView2\\AdditionalBrowserArguments, because it opens a
debugging port."""

import base64
import ctypes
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
import urllib.parse
import urllib.request
import wave
from ctypes import wintypes
from pathlib import Path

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
WM_CLOSE, WM_COMMAND, IDYES, IDNO = 0x10, 0x111, 6, 7
WM_SYSCOMMAND, SC_CLOSE = 0x112, 0xF060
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
        except OSError as e:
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


def transcribe(rid):
    reply = api(
        "/api/transcribe",
        {"model": "small", "language": "en", "device": "cpu", "prompt": "", "recordings": [rid]},
    )
    if not reply.get("ok"):
        fail(f"transcription did not start: {reply}")


def evaluate(url, expression):
    """The value of a JavaScript expression in the page, through its DevTools WebSocket."""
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
        params = {"expression": expression, "returnByValue": True}
        text = json.dumps({"id": 1, "method": "Runtime.evaluate", "params": params}).encode()
        size = len(text)
        length = bytes([0x80 | size]) if size < 126 else b"\xfe" + struct.pack(">H", size)
        mask = os.urandom(4)
        sock.sendall(b"\x81" + length + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(text)))
        while True:
            head = reply.read(2)
            if len(head) < 2 or head[0] & 0x0F == 8:
                raise OSError("the WebSocket closed")
            size = head[1] & 0x7F
            if size > 125:
                size = int.from_bytes(reply.read(2 if size == 126 else 8), "big")
            answer = json.loads(reply.read(size))
            if answer.get("id") == 1:
                return answer["result"]["result"].get("value")


def page(expression):
    """The value of a JavaScript expression in the app's page, or None without a page."""
    # Windows is slow to refuse a closed port, which makes the start times coarse
    socket.create_connection(("127.0.0.1", 9222), timeout=0.05).close()
    with web.open(DEVTOOLS, timeout=5) as reply:
        pages = json.load(reply)
    for found in pages:
        if found["url"].startswith(URL) and found["title"] == "Transcribey":
            return evaluate(found["webSocketDebuggerUrl"], expression)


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


def close_unsaved(app):
    """A read-only project file makes every save fail, and the app then asks before it closes."""
    project = DATA / "project.json"
    os.chmod(project, stat.S_IREAD)
    try:
        page(
            '(() => { const t = document.querySelector("#list textarea"); t.value += " x"; '
            't.dispatchEvent(new Event("input")); })()'
        )
        failed = 'document.querySelector("#saveState").dataset.state === "error"'
        wait("failed save", 30, lambda: page(failed))
        main = app_windows()[0]
        for answer in (IDNO, IDYES):
            send(main, WM_CLOSE)
            question = wait("question about unsaved edits", 30, dialogs)[0]
            send(question, WM_COMMAND, answer)
            wait("closed question", 30, lambda: not dialogs())
            if answer == IDNO:
                stays_open(app, "answering No")
        wait("end of every Transcribey.exe", 60, lambda: ended(app))
    finally:
        os.chmod(project, stat.S_IREAD | stat.S_IWRITE)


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


def installed_model():
    item = api("/api/installs")["items"]["small"]
    if item["phase"] in ("error", "cancelled"):
        fail(f"model download: {item}")
    return item["phase"] == "done"


def finished():
    status = api("/api/status")
    if status["running"]:
        return None
    if status["phase"] != "done":
        fail(f"transcription: {status}")
    return True


def nvidia_files(rid):
    """With the files of check_nvidia.py in place, the engine's process loads them, and the app
    can still delete them. NVIDIA_FILES names the data folder that holds them."""
    source = os.environ.get("NVIDIA_FILES")
    if not source:
        return
    step("NVIDIA files")
    offer = api("/api/state")["env"]["nvidia"]["state"]
    if offer:
        fail(f"a computer without a card is offered the NVIDIA files: {offer!r}")
    shutil.copytree(Path(source, "nvidia"), DATA / "nvidia")
    if api("/api/state")["env"]["nvidia"]["state"] != "installed":
        fail("the app does not see the NVIDIA files")
    transcribe(rid)
    wait("finished transcription", 600, finished)
    held = run(["tasklist", "/m", "cublas64_12.dll"], 60).stdout
    if "Transcribey.exe" not in held:
        fail(f"the app did not load the NVIDIA files: {held}")
    reply = api("/api/install/remove", {"name": "nvidia"})
    left = [p.name for p in (DATA / "nvidia", *DATA.glob(".part-*")) if p.exists()]
    if not reply.get("ok") or left:
        fail(f"the NVIDIA files were not deleted: {reply}, {left}")


def test(setup, tmp, shot):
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
        or "sherpa" in name
        or "nemotron" in name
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

    step("second copy")
    run([str(EXE)], 60)
    if len(app_windows()) != 1 or app.poll() is not None:
        fail(f"expected one window of the first copy, saw {windows()}")

    step("transcribe")
    speech = tmp / "speech.wav"
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.SetOutputToWaveFile($env:WAV); $s.Speak($env:TEXT); $s.Dispose()"
    )
    made = run(
        ["powershell", "-NoProfile", "-Command", script],
        60,
        env={**os.environ, "WAV": str(speech), "TEXT": SPEECH},
    )
    if made.returncode or not speech.is_file():
        fail(f"no speech file: {made.stderr}")
    rid = upload(speech)
    api("/api/install", {"name": "small"})
    wait("downloaded model", 600, installed_model)
    transcribe(rid)
    wait("finished transcription", 600, finished)
    text = api("/export.txt").lower()
    if not all(word in text for word in ("fox", "dog", "english")):
        fail(f"unexpected transcript: {text!r}")

    nvidia_files(rid)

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
    app, seconds = start({"HTTP_PROXY": nowhere, "HTTPS_PROXY": nowhere})
    times = [seconds]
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
    app, seconds = start()
    times.append(seconds)
    close(app)

    step("close with an unsaved edit")
    app, seconds = start()
    times.append(seconds)
    close_unsaved(app)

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

    step("uninstall")
    project = DATA / "project.json"
    run([str(PROGRAM / "unins000.exe"), *SILENT], 300)
    wait("removal of the program folder", 120, lambda: not PROGRAM.exists())
    if not project.is_file():
        fail(f"{project} is gone")


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    if PROGRAM.exists() or DATA.exists() or pids():
        fail(f"Transcribey is already on this computer ({PROGRAM}, {DATA})")
    setup = Path(sys.argv[1]).resolve()
    shot = setup.parent / "window.png"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        try:
            allow_debugging(True)
            test(setup, Path(tmp), shot)
        except BaseException:
            print(f"windows: {windows()}; processes: {pids()}", flush=True)
            if not shot.exists():
                screenshot(shot)
            run(["taskkill", "/F", "/T", "/IM", "Transcribey.exe"], 30)
            raise
        finally:
            allow_debugging(False)
    print("All steps passed.")


if __name__ == "__main__":
    main()
