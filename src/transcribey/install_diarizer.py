"""Install speaker splitting: sherpa-onnx's diarization tool and the Nemotron 3 model.

Run: python -m transcribey.install_diarizer [--data DIR]
"""

import argparse
import http.client
import os
import posixpath
import re
import shutil
import signal
import tarfile
import tempfile
from pathlib import Path

from . import diarize, fetch

RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
# TODO: pin the first stable sherpa-onnx release that ships this tool, with its hash; the nightly
# is rebuilt daily, so its hash cannot be pinned.
TOOL_URL = RELEASES + "/nightly/sherpa-onnx-nightly-{}-shared.tar.bz2"
MODEL_URL = (
    RELEASES
    + "/speaker-segmentation-models/sherpa-onnx-nemotron-3-diarization-fp32-2026-12-21.tar.bz2"
)
MODEL_SHA256 = "89b103771df3407cd8f717dddc05c28b798c1942c7f103c5f6412b077e129d5c"
MODEL_SIZE = 137_663_605


def _get(url, dest, on_progress, cancelled, **expected):
    """A download that prints its progress, unless on_progress takes it."""
    print(f"Downloading {url}")
    shown = 0

    def tenths(got, total):
        nonlocal shown
        if total and got * 10 // total > shown:
            shown = got * 10 // total
            print(f"  {shown * 10}% of {total / 1e6:.0f} MB")

    fetch.download(url, dest, on_progress=on_progress or tenths, cancelled=cancelled, **expected)


def _check(cancelled):
    if cancelled and cancelled():
        raise fetch.Cancelled()


def _copy(tar, member, dest):
    """One member's content into dest, following links inside the archive; never extracted."""
    for _ in range(8):
        if member.issym():
            target = posixpath.join(posixpath.dirname(member.name), member.linkname)
        elif member.islnk():
            target = member.linkname
        else:
            break
        member = tar.getmember(posixpath.normpath(target))
    if not member.isreg():
        raise OSError(f"unexpected entry in the archive: {member.name}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tar.extractfile(member) as src, open(dest, "wb") as out:
        shutil.copyfileobj(src, out, 1 << 20)


def unpack_tool(archive, dest, system):
    """The tool into dest/bin and the libraries it needs beside it."""
    windows = system.startswith("windows")
    exe = diarize.TOOL + (".exe" if windows else "")
    lib_folder, lib_name = (
        ("bin", r"[\w.+-]+\.dll") if windows else ("lib", r"libonnxruntime[\w.+-]*")
    )
    found = set()
    with tarfile.open(archive, "r:bz2") as tar:
        for member in tar.getmembers():
            parts = member.name.split("/")
            if len(parts) < 2 or member.isdir():
                continue
            folder, name = parts[-2], parts[-1]
            if folder == "bin" and name == exe:
                _copy(tar, member, dest / "bin" / exe)
                (dest / "bin" / exe).chmod(0o755)
                found.add("tool")
            elif folder == lib_folder and re.fullmatch(lib_name, name):
                _copy(tar, member, dest / lib_folder / name)
                found.add("library")
    if found != {"tool", "library"}:
        raise OSError("the sherpa-onnx archive does not hold the tool and its libraries")


def unpack_model(archive, dest):
    with tarfile.open(archive, "r:bz2") as tar:
        for member in tar.getmembers():
            if posixpath.basename(member.name) == "nemotron-3-diarization.onnx":
                _copy(tar, member, dest / "model.onnx")
                return
    raise OSError("the model archive does not hold the model")


def _replaceable(folder):
    """An empty folder or an earlier install; not a link, a file or anything else."""
    if folder.is_symlink() or not folder.is_dir():
        return False
    return (folder / "model.onnx").is_file() or not any(folder.iterdir())


def install(data_dir, system, on_progress=None, cancelled=None, prefix="diarizer-"):
    """Everything into <data>/diarizer, replacing an earlier install only when complete.
    on_progress(got, total) counts both downloads together."""
    data = Path(data_dir).resolve()
    data.mkdir(parents=True, exist_ok=True)
    final = diarize.diarizer_dir(data)
    if os.path.lexists(final) and not _replaceable(final):
        raise OSError(f"{final} exists and is not a speaker-splitting install. Move it first.")
    tool_bytes = 0

    def tool_progress(got, total):
        nonlocal tool_bytes
        tool_bytes = max(got, total)
        on_progress(got, tool_bytes + MODEL_SIZE)

    def model_progress(got, total):
        on_progress(tool_bytes + got, tool_bytes + total)

    with tempfile.TemporaryDirectory(dir=data, prefix=prefix) as tmp:
        tmp = Path(tmp)
        new = tmp / "new"
        url = TOOL_URL.format(system)
        _get(url, tmp / "tool.tar.bz2", on_progress and tool_progress, cancelled)
        print("Unpacking the tool…")
        unpack_tool(tmp / "tool.tar.bz2", new, system)
        _check(cancelled)
        _get(
            MODEL_URL,
            tmp / "model.tar.bz2",
            on_progress and model_progress,
            cancelled,
            size=MODEL_SIZE,
            sha256=MODEL_SHA256,
        )
        print("Unpacking the model…")
        unpack_model(tmp / "model.tar.bz2", new)
        _check(cancelled)
        if final.exists():
            final.rename(tmp / "old")
        try:
            new.rename(final)
        except BaseException:
            if (tmp / "old").exists():
                (tmp / "old").rename(final)
            raise
    return final


def _stop(*_):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # let the cleanup finish
    raise SystemExit("Stopped. Speaker splitting was not installed.")


def main():
    ap = argparse.ArgumentParser(
        prog=diarize.COMMAND,
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument(
        "--data", default="transcribey_work", help="the same --data folder you give transcribey"
    )
    args = ap.parse_args()
    system = diarize.platform_name()
    if not system:
        raise SystemExit("Speaker splitting is not available for this computer.")
    signal.signal(signal.SIGTERM, _stop)
    try:
        final = install(args.data, system)
    except (OSError, KeyError, EOFError, http.client.HTTPException, tarfile.TarError) as e:
        raise SystemExit(f"Could not install speaker splitting: {e}") from None
    print(f"Done. Installed in {final}. Reload the app.")


if __name__ == "__main__":
    main()
