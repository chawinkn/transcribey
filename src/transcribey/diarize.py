"""Who speaks when, from NVIDIA Nemotron 3 Diarization run by sherpa-onnx's command-line tool.

Installed by install_diarizer.py into <data>/diarizer/: bin/ and lib/ as siblings, and
model.onnx."""

import os
import platform
import re
import subprocess
import tempfile
import wave
from pathlib import Path

from .project import SPLIT_PREFIX

COMMAND = "python -m transcribey.install_diarizer"
TOOL = "sherpa-onnx-online-speaker-diarization"
SIZE = 180_000_000  # about what an install downloads: the model and the tool
NEED = 620_000_000  # about what it takes on disk at its peak: the archives beside the files
PLATFORMS = {
    ("Linux", "x86_64"): "linux-x64",
    ("Linux", "aarch64"): "linux-arm64",
    ("Darwin", "arm64"): "macos-arm64",
    ("Darwin", "x86_64"): "macos-x64",
    ("Windows", "AMD64"): "windows-x64",
    ("Windows", "ARM64"): "windows-arm64",
}
_TURN = re.compile(r"\s*(\d+(?:\.\d+)?) -- (\d+(?:\.\d+)?) speaker_(\d+)\s*")


def platform_name():
    """The sherpa-onnx build for this computer, or None."""
    return PLATFORMS.get((platform.system(), platform.machine()))


def diarizer_dir(data_dir):
    return Path(data_dir) / "diarizer"


def tool_path(data_dir):
    exe = TOOL + (".exe" if platform.system() == "Windows" else "")
    return diarizer_dir(data_dir) / "bin" / exe


def diarizer_state(data_dir):
    """installed, missing or unsupported."""
    if not platform_name():
        return "unsupported"
    model = diarizer_dir(data_dir) / "model.onnx"
    return "installed" if tool_path(data_dir).is_file() and model.is_file() else "missing"


def removable(data_dir):
    """Whether speaker splitting is installed in the data folder itself, not linked from
    elsewhere."""
    folder = diarizer_dir(data_dir)
    inside = folder.resolve() == Path(data_dir).resolve() / folder.name
    return inside and not folder.is_symlink() and diarizer_state(data_dir) == "installed"


def disk_size(data_dir):
    """The bytes of the install, without the audio copy of a run."""
    files = diarizer_dir(data_dir).rglob("*")
    return sum(
        p.stat().st_size for p in files if p.is_file() and not p.name.startswith(SPLIT_PREFIX)
    )


def parse_turns(output):
    """[[start, end, who], ...] by start time from the tool's output; other lines are ignored."""
    found = (_TURN.fullmatch(line) for line in output.splitlines())
    return sorted([float(m[1]), float(m[2]), int(m[3])] for m in found if m)


def _write_wav(audio_path, wav_path, cancelled):
    """The audio as 16 kHz mono 16-bit, frame by frame. False when cancelled."""
    import av

    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    with av.open(str(audio_path)) as c, wave.open(str(wav_path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)

        def write(frame):
            for f in resampler.resample(frame) or []:
                out.writeframes(f.to_ndarray().tobytes())

        if not c.streams.audio:
            raise RuntimeError("no audio could be read from this file")
        for frame in c.decode(c.streams.audio[0]):
            if cancelled():
                return False
            write(frame)
        write(None)
        if not out.getnframes():
            raise RuntimeError("no audio could be read from this file")
    return True


def run(args, cwd, cancelled, failed):
    """What a program printed on both streams; None when cancelled. failed starts the error."""
    proc = subprocess.Popen(
        args,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        while True:
            if cancelled():
                return None
            try:
                out, err = proc.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                pass
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    output = f"{out}\n{err}"
    if proc.returncode:
        useful = [
            line.strip()
            for line in output.splitlines()
            if line.strip() and not _TURN.fullmatch(line)
        ]
        raise RuntimeError(
            f"{failed} (exit code {proc.returncode}): "
            f"{useful[-1][:300] if useful else 'no message'}"
        )
    return output


def turns(audio_path, data_dir, cancelled):
    """[[start, end, who], ...] for the whole file; turns may overlap. None when cancelled."""
    folder = diarizer_dir(data_dir)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=SPLIT_PREFIX, suffix=".wav")
    os.close(fd)
    try:
        if not _write_wav(audio_path, tmp, cancelled):
            return None
        # file names relative to the folder keep a non-ASCII data folder out of the arguments
        output = run(
            [
                os.path.abspath(tool_path(data_dir)),
                "--model=model.onnx",
                "--chunk-size-ms=27200",
                f"--num-threads={min(4, os.cpu_count() or 1)}",
                "--min-duration-on=0.2",
                "--min-duration-off=0.3",
                os.path.basename(tmp),
            ],
            folder,
            cancelled,
            "speaker splitting failed",
        )
        return None if output is None else parse_turns(output)
    finally:
        os.unlink(tmp)
