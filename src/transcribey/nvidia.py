"""The NVIDIA library files that CTranslate2 needs to use a graphics card on Windows.

They come from NVIDIA's package on PyPI into <data>/nvidia/. CTranslate2's Windows build needs
cuBLAS only: it is built without cuDNN."""

import ctypes
import importlib.util
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

VERSION = "12.9.2.10"
URL = (
    "https://files.pythonhosted.org/packages/20/e2/"
    "fc9a0e985249d873150276d5afb02e39a66817fedbf1a385724393e505ed/"
    f"nvidia_cublas_cu12-{VERSION}-py3-none-win_amd64.whl"
)
SIZE = 553_162_896
SHA256 = "623f43027d40d44ceadf0043f002bd25cf353e8f13ce90b9a87057019f560661"
# name in <data>/nvidia/ -> (path in the package, size)
FILES = {
    "cublas64_12.dll": ("nvidia/cublas/bin/cublas64_12.dll", 102_518_272),
    "cublasLt64_12.dll": ("nvidia/cublas/bin/cublasLt64_12.dll", 668_673_536),
    "License.txt": (f"nvidia_cublas_cu12-{VERSION}.dist-info/licenses/License.txt", 59_262),
}
DISK = sum(size for _, size in FILES.values())
NEED = SIZE + DISK  # the package and the files side by side

MIN_DRIVER = (528, 33)  # NVIDIA's minimum on Windows for CUDA 12
MIN_COMPUTE = 7.0  # the first cards that run float16
MIN_MEMORY = 2000  # MiB, for the smallest listed model
# MiB for a Large v3 model in float16. faster-whisper's README measures 4,525 MB for large with
# beam size 5, and the Windows desktop takes memory too, so a 4 GB card is short and 6 GB fits.
LARGE_MEMORY = 5500
RETRY_SECONDS = 60  # after nvidia-smi gives no answer in time

_data = None
_broken = False
_rows, _retry_at = None, 0.0


def use_data(folder):
    """The data folder whose files this process uses."""
    global _data
    _data = None if folder is None else Path(folder)


def data_dir():
    return _data


def folder(data):
    return Path(data) / "nvidia"


def installed(data):
    try:
        return all((folder(data) / n).stat().st_size == size for n, (_, size) in FILES.items())
    except OSError:
        return False


def _packaged():
    return getattr(sys, "frozen", False)


def usable():
    """Whether this process may use a graphics card. The packaged app holds no NVIDIA files, so
    only the ones in its data folder count."""
    if not _packaged():
        return True
    return _data is not None and not _broken and installed(_data)


def load():
    """Load the files of the data folder by their full paths, so that CTranslate2, which asks by
    name, gets these and none from the PATH. Why they could not be loaded, or None."""
    global _broken
    if os.name != "nt" or _data is None or not installed(_data):
        return None
    try:
        # cublas64 needs cublasLt64, so that one comes first
        for name in ("cublasLt64_12.dll", "cublas64_12.dll"):
            # search only beside the file and in System32
            ctypes.WinDLL(str(folder(_data).resolve() / name), winmode=0x100 | 0x800)
    except OSError as e:
        _broken = True
        return str(e)
    return None


def _query(fields):
    """One list of values per card from nvidia-smi, which comes with the driver; [] when it
    cannot answer, None when it does not answer in time."""
    system = os.environ.get("SystemRoot", r"C:\Windows")
    try:
        done = subprocess.run(
            [
                os.path.join(system, "System32", "nvidia-smi.exe"),
                f"--query-gpu={fields}",
                "--format=csv,noheader,nounits",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return None
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode:
        return []
    return [[v.strip() for v in line.split(",")] for line in done.stdout.splitlines() if line]


def _cards():
    """[driver, MiB, compute capability or None] per card. Only an answer with a card is kept."""
    global _rows, _retry_at
    if _rows or time.monotonic() < _retry_at:
        return _rows or []
    rows = _query("driver_version,memory.total,compute_cap")
    if rows == []:  # an old driver does not know compute_cap
        rows = _query("driver_version,memory.total")
        rows = rows and [[*row, None] for row in rows]
    if rows is None:
        _retry_at = time.monotonic() + RETRY_SECONDS
        return []
    _rows = rows or None
    return rows


def forget():
    """Ask nvidia-smi again."""
    global _rows, _retry_at
    _rows, _retry_at = None, 0.0


def card():
    """ "ok" with a card that can run a model, "driver" when only its driver is too old, else
    None."""
    found = None
    for row in _cards():
        try:
            driver, memory, compute = row
            old = tuple(int(part) for part in driver.split(".")[:2]) < MIN_DRIVER
            if int(memory) < MIN_MEMORY or (compute and float(compute) < MIN_COMPUTE):
                continue
        except ValueError:
            continue
        if old:
            found = "driver"
        elif compute:
            return "ok"
    return found


def small_card():
    """Whether this computer's card is known to be too small for the large models."""
    if platform.system() != "Windows":
        return False
    sizes = []
    for row in _cards():
        try:
            _, memory, compute = row
            if compute and float(compute) >= MIN_COMPUTE:
                sizes.append(int(memory))
        except ValueError:
            continue
    return bool(sizes) and max(sizes) < LARGE_MEMORY


def _elsewhere():
    """Whether a Python installation already has the files, from pip or on the PATH."""
    if _packaged():
        return False
    name = "cublas64_12.dll"
    spec = importlib.util.find_spec("nvidia")
    bases = (spec and spec.submodule_search_locations) or []
    places = [Path(base, "cublas", "bin") for base in bases]
    places += [Path(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    return any(Path(place, name).is_file() for place in places)


def state(data):
    """installed, missing (offer the download), driver (too old), or "" for nothing to show."""
    if installed(data):
        return "installed"
    if (platform.system(), platform.machine()) != ("Windows", "AMD64") or _elsewhere():
        return ""
    return {"ok": "missing", "driver": "driver"}.get(card(), "")
