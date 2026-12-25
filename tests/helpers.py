import io
import os
import time
import wave
from pathlib import Path
from unittest import mock

from transcribey import audio, project
from transcribey.transcribe import (
    ProcessEngine,
)

if os.name == "nt":
    # an open lock file stops Windows from deleting a test's temporary folder; OneCopyTest tests
    # the lock in processes of their own, which do not import this module
    project.lock_folder = lambda folder: folder.mkdir(parents=True, exist_ok=True)


def wav(seconds=0.2):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(8000)
        w.writeframes(b"\0\0" * int(8000 * seconds))
    return b.getvalue()


def upload(p, name, data):
    return p.add_upload(io.BytesIO(data), len(data), name)


def texts(p):
    return [(ln["rec"], ln["text"]) for ln in p.state()["lines"]]


def seg(start, text, conf=-0.3, no_speech=0.0):
    return {"start": start, "end": start + 1, "text": text, "conf": conf, "no_speech": no_speech}


def compressed(path, codec, seconds=4.0):
    """A file of noise, so that its size grows with its length."""
    import av
    import numpy as np

    noise = np.random.default_rng(0).integers(-8000, 8000, int(seconds * 16000), dtype="int16")
    with av.open(str(path), "w") as out:
        stream = out.add_stream(codec, rate=16000)
        stream.layout = "mono"
        frame = av.AudioFrame.from_ndarray(noise[None, :], format="s16", layout="mono")
        frame.sample_rate = 16000
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            out.mux(packet)
    return Path(path).read_bytes()


class ChildEngine:
    """Runs inside the child process of ProcessEngine; some model names crash it the way a CUDA
    abort does."""

    available = staticmethod(lambda: True)

    def __init__(self, model_name, prefer_cpu, on_status):
        if model_name == "crash-on-load" and not prefer_cpu:
            os._exit(134)
        if model_name == "hang-load":
            time.sleep(60)
        self.model_name, self.device, self.language = (
            model_name,
            "cpu" if prefer_cpu else "cuda",
            "",
        )
        on_status(message=f"loaded on {self.device}")

    def transcribe(self, path, language, prompt, clip=None):
        if self.model_name == "hang-read":
            time.sleep(60)
        if self.model_name == "reads":
            list(audio.frames(path))
        if self.model_name == "clip":
            return 4.0, iter([seg(clip[0] if clip else 0, f"clip {clip}")])
        if self.model_name == "crash-always":
            os._exit(134)
        if self.model_name == "crash-once" and not os.path.exists(path + ".crashed"):
            open(path + ".crashed", "w").close()
            os._exit(134)
        self.language = language or "th"

        def gen():
            for i in range(40 if self.model_name == "slow" else 2):
                if self.model_name == "crash-mid-run" and self.device == "cuda" and i == 1:
                    os._exit(134)
                if self.model_name == "slow":
                    time.sleep(0.05)
                yield {**seg(i, f"{self.device} {os.getpid()} line {i}"), "words": []}

        return 4.0, gen()

    def voice(self, path):
        if self.model_name == "hang-voice":
            time.sleep(60)
        if self.model_name == "crash-in-voice":
            os._exit(134)
        if self.model_name == "bad-voice":
            raise ValueError("no vad")
        return [[0.0, 1.5]]


class IsolatedEngine(ProcessEngine):
    INNER = ChildEngine


class FakeEngine:
    segments = [
        seg(0, " hello "),
        seg(1, ""),
        seg(2, "noise", conf=-1.5, no_speech=0.9),
        seg(3, "world"),
    ]
    speech = [[0.0, 3.5]]
    job = None

    def __init__(self, model_name, prefer_cpu, on_status, cancelled=None):
        self.device = "cpu"

    @staticmethod
    def available():
        return True

    def transcribe(self, path, language, prompt, clip=None):
        return 4.0, iter(self.segments)

    def voice(self, path):
        return self.speech


def w(text, start, end, prob=0.9):
    return {"text": text, "start": start, "end": end, "prob": prob}


def pw(text, prob=0.9):
    return {"text": text, "prob": prob}


def hold_open(names):
    """A patch that makes deleting the files of these names fail, as Windows does for a file that
    is open. The set can change while the patch is on."""
    unlink = Path.unlink

    def held(path, *args, **kwargs):
        if path.name in names:
            raise PermissionError(13, "The file is in use", str(path))
        unlink(path, *args, **kwargs)

    return mock.patch.object(Path, "unlink", held)
