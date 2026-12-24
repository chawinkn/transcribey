"""Install the setup file, test the installed app, and uninstall it. Windows only; run it on a
computer without Transcribey: python packaging/smoke_test.py SETUP.exe"""

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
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
DIALOG = "#32770"
web = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def step(text):
    print(f"== {text}", flush=True)


def fail(text):
    print(f"FAIL: {text}", flush=True)
    sys.exit(1)


def wait(what, seconds, check):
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
        time.sleep(0.5)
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


def test(setup, tmp):
    step("install")
    log = tmp / "setup.log"
    result = run([str(setup), *SILENT, "/SP-", f"/LOG={log}"], 600)
    if result.returncode:
        print(log.read_text(errors="replace")[-3000:] if log.exists() else "no log")
        fail(f"setup exited with {result.returncode}")
    for path in (EXE, SHORTCUT):
        if not path.is_file():
            fail(f"{path} is missing")

    step("start")
    # no console and no standard streams, as when started from the Start menu
    app = subprocess.Popen([str(EXE)], creationflags=subprocess.DETACHED_PROCESS)
    env = wait("answer from the app", 90, lambda: api("/api/state"))["env"]
    if not env["engine"]:
        fail(f"the speech engine does not load: {env}")

    step("window")
    wait("window titled Transcribey", 60, app_windows)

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
    transcribe(upload(long))
    main = app_windows()[0]
    for answer in (IDNO, IDYES):
        if not api("/api/status")["running"]:
            fail("the transcription ended before the window could be closed")
        send(main, WM_CLOSE)
        question = wait("question", 30, dialogs)[0]
        send(question, WM_COMMAND, answer)
        wait("closed question", 30, lambda: not dialogs())
        if answer == IDNO:
            time.sleep(3)
            if app.poll() is not None or not app_windows():
                fail("answering No closed the app")

    step("no process is left")
    wait("end of every Transcribey.exe", 60, lambda: app.poll() is not None and not pids())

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
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        try:
            test(Path(sys.argv[1]).resolve(), Path(tmp))
        except BaseException:
            print(f"windows: {windows()}; processes: {pids()}", flush=True)
            run(["taskkill", "/F", "/T", "/IM", "Transcribey.exe"], 30)
            raise
    print("All steps passed.")


if __name__ == "__main__":
    main()
