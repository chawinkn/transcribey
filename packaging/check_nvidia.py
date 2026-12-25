"""Download the real NVIDIA files, stop and repeat the download, and load them. Windows only; a
graphics card is not needed: python packaging/check_nvidia.py DATA
The files stay in DATA/nvidia."""

import ctypes
import os
import re
import subprocess
import sys
import tempfile
import time
from importlib.util import find_spec
from pathlib import Path

from transcribey import installs, nvidia, transcribe
from transcribey.project import Project

# what CTranslate2 asks cuBLAS for
SYMBOLS = ("cublasCreate_v2", "cublasDestroy_v2", "cublasSetStream_v2", "cublasGemmEx")


def fail(text):
    print(f"FAIL: {text}", flush=True)
    sys.exit(1)


def wait(downloads, phases, done=lambda item: True, seconds=900):
    end = time.time() + seconds
    while time.time() < end:
        item = downloads.status()["nvidia"]
        if item["phase"] in phases and done(item):
            return item
        if item["phase"] == "error":
            fail(item["error"])
        time.sleep(0.2)
    fail(f"the download stayed at {item}")


def ctranslate2_needs_only_cublas():
    library = Path(find_spec("ctranslate2").origin).parent / "ctranslate2.dll"
    names = re.findall(rb"(?i)(?:cu[a-z]+|nv[a-z]+)\d*_?\d*\.dll", library.read_bytes())
    found = sorted({n.decode().lower() for n in names})
    print(f"ctranslate2.dll names these NVIDIA libraries: {found}")
    if found != ["cublas64_12.dll", "nvcuda.dll"]:
        fail("CTranslate2 needs other files than the app downloads")


def load(data):
    """In a process of its own, with another cublas64_12.dll first on the PATH: load, say where
    from, and hold the files until the parent writes a line."""
    nvidia.use_data(data)
    error = nvidia.load()
    if error:
        fail(f"the files did not load: {error}")
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]
    for name in ("cublas64_12.dll", "cublasLt64_12.dll"):
        library = ctypes.CDLL(name)  # by name, as CTranslate2 asks
        path = ctypes.create_unicode_buffer(1000)
        kernel32.GetModuleFileNameW(library._handle, path, 1000)
        if not os.path.samefile(os.path.dirname(path.value), nvidia.folder(data)):
            fail(f"{name} came from {path.value}")
        if name == "cublas64_12.dll":
            for symbol in SYMBOLS:
                getattr(library, symbol)
    print("loaded", flush=True)
    sys.stdin.readline()


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--load":
        return load(Path(sys.argv[2]))
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    data = Path(sys.argv[1]).resolve()
    ctranslate2_needs_only_cublas()
    print(f"card on this computer: {nvidia.card()}")
    nvidia.card = lambda: "ok"  # the download is offered with a card only
    downloads = installs.Installs(data, transcribe.Job(Project(data)))

    if error := downloads.add("nvidia"):
        fail(error)
    wait(downloads, ("downloading",), lambda item: item["got"] > 0)
    downloads.cancel("nvidia")
    wait(downloads, ("cancelled",))
    if nvidia.folder(data).exists() or list(data.glob(".part-*")):
        fail("a stopped download left files")
    began = time.monotonic()
    downloads.add("nvidia")
    wait(downloads, ("done",))
    print(f"installed in {time.monotonic() - began:.0f} s")
    for file in sorted(nvidia.folder(data).iterdir()):
        print(f"  {file.stat().st_size:>11,} {file.name}")

    with tempfile.TemporaryDirectory() as decoy:
        Path(decoy, "cublas64_12.dll").write_bytes(b"not a library")
        child = subprocess.Popen(
            [sys.executable, __file__, "--load", str(data)],
            cwd=decoy,
            env={**os.environ, "PATH": decoy + os.pathsep + os.environ["PATH"]},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        line = child.stdout.readline().strip()
        if line != "loaded":
            child.kill()
            fail(f"loading: {line}")
        print("loaded from the data folder, with another copy first on the PATH")
        probe = data / "renamed"
        try:
            nvidia.folder(data).rename(probe)
        except OSError:
            print("Windows keeps the folder in place while a process has the files loaded")
        else:
            probe.rename(nvidia.folder(data))
            print("Windows lets the folder move while a process has the files loaded")
        child.communicate("\n", timeout=30)
    downloads.close()
    print("All steps passed.")


if __name__ == "__main__":
    main()
