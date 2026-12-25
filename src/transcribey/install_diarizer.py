"""Install speaker splitting: sherpa-onnx's diarization tool and the Nemotron 3 model.

Run: python -m transcribey.install_diarizer [--data DIR]
"""

import argparse
import bz2
import contextlib
import http.client
import io
import os
import posixpath
import re
import shutil
import signal
import tarfile
import tempfile
import threading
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
# a larger file in an archive is refused: the model, the largest real one, has 398 MB
MEMBER_LIMIT = 800_000_000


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
    if member.size > MEMBER_LIMIT:
        raise OSError(f"the archive holds a file that is too large: {member.name}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tar.extractfile(member) as src, open(dest, "wb") as out:
        shutil.copyfileobj(src, out, 1 << 20)


class _Arriving(io.RawIOBase):
    """A file that is still being downloaded, read as a whole one: a read waits for its bytes."""

    def __init__(self, path, cancelled):
        super().__init__()
        self.path, self.cancelled = path, cancelled
        self.complete = threading.Event()  # no more bytes will come
        self.broken = False  # what was read so far no longer counts
        self.furthest = 0
        self._file = None

    def readable(self):
        return True

    def seekable(self):
        return True

    def seek(self, offset, whence=os.SEEK_SET):
        return self._file.seek(offset, whence) if self._file else 0

    def tell(self):
        return self._file.tell() if self._file else 0

    def readinto(self, buffer):
        while True:
            _check(self.cancelled)
            if self.broken:
                raise OSError("the download started again")
            complete = self.complete.is_set()  # before the read, so the last bytes are not missed
            if not self._file and self.path.exists():
                self._file = open(self.path, "rb", buffering=0)
            got = self._file.readinto(buffer) if self._file else 0
            if got:
                self.furthest = max(self.furthest, self._file.tell())
            if got or complete:
                return got
            self.complete.wait(0.02)

    def close(self):
        if self._file:
            self._file.close()
        super().close()


class _Unpacking:
    """One archive into its own folder, in a thread that can start before the download ends."""

    def __init__(self, archive, folder, unpack, cancelled, complete=False):
        self.archive, self.folder, self.unpack = archive, folder, unpack
        self.cancelled, self.error = cancelled, None
        self.source = _Arriving(archive, cancelled)
        if complete:
            self.source.complete.set()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        try:
            with self.source:
                self.unpack(self.source, self.folder)
        except BaseException as e:  # raised again, or retried, by the installing thread
            self.error = e

    def restart(self):
        self.source.broken = True

    def alive(self, wait=0.0):
        self._thread.join(wait)
        return self._thread.is_alive()

    def stop(self):
        self.source.broken = True
        self.source.complete.set()
        self._thread.join()

    def again(self):
        """Over, from the downloaded and checked file."""
        shutil.rmtree(self.folder, ignore_errors=True)
        return _Unpacking(self.archive, self.folder, self.unpack, self.cancelled, complete=True)


def _finish(jobs, on_unpack, cancelled):
    """Wait for every archive. on_unpack(got, total) counts the bytes of the archives read."""
    sizes = [job.archive.stat().st_size for job in jobs]
    retried = set()
    while True:
        alive = [job.alive(0.1) for job in jobs]
        _check(cancelled)
        for i, job in enumerate(jobs):
            # a job can end well before its download starts again
            if not alive[i] and (job.error or job.source.broken):
                if i in retried:
                    raise job.error
                # it read a download that started again, or failed for good: the whole file says
                retried.add(i)
                jobs[i] = job.again()
                alive[i] = True
        if on_unpack:
            read = (job.source.furthest if a else n for job, a, n in zip(jobs, alive, sizes))
            on_unpack(sum(read), sum(sizes))
        if not any(alive):
            return


@contextlib.contextmanager
def _tar(source):
    """The members of a .tar.bz2 in order, decompressing it only once. source: a path or a file."""
    with bz2.BZ2File(source) as raw, tarfile.open(fileobj=raw, mode="r:") as tar:
        yield tar


def unpack_tool(archive, dest, system):
    """The tool into dest/bin and the libraries it needs beside it."""
    windows = system.startswith("windows")
    exe = diarize.TOOL + (".exe" if windows else "")
    lib_folder, lib_name = (
        ("bin", r"[\w.+-]+\.dll") if windows else ("lib", r"libonnxruntime[\w.+-]*")
    )
    wanted, links = [], []
    with _tar(archive) as tar:
        for member in tar:
            parts = member.name.split("/")
            if len(parts) < 2 or member.isdir():
                continue
            folder, name = parts[-2], parts[-1]
            if folder == "bin" and name == exe:
                entry = ("tool", dest / "bin" / exe)
            elif folder == lib_folder and re.fullmatch(lib_name, name):
                entry = ("library", dest / lib_folder / name)
            else:
                continue
            wanted.append(entry)
            if member.issym() or member.islnk():
                links.append((member, entry[1]))  # following one goes back in the archive
            else:
                _copy(tar, member, entry[1])
        for member, path in links:
            _copy(tar, member, path)
    for kind, path in wanted:
        if kind == "tool":
            path.chmod(0o755)
    if {kind for kind, _ in wanted} != {"tool", "library"}:
        raise OSError("the sherpa-onnx archive does not hold the tool and its libraries")


def unpack_model(archive, dest):
    with _tar(archive) as tar:
        for member in tar:
            if posixpath.basename(member.name) == "nemotron-3-diarization.onnx":
                _copy(tar, member, dest / "model.onnx")
                return
    raise OSError("the model archive does not hold the model")


def _replaceable(folder):
    """An empty folder or an earlier install; not a link, a file or anything else."""
    if folder.is_symlink() or not folder.is_dir():
        return False
    return (folder / "model.onnx").is_file() or not any(folder.iterdir())


def install(data_dir, system, on_progress=None, cancelled=None, prefix="diarizer-", on_unpack=None):
    """Everything into <data>/diarizer, replacing an earlier install only when complete.
    on_progress(got, total) counts both downloads together. The archives are unpacked while they
    download, and on_unpack(got, total) reports what is left to unpack afterwards."""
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
        jobs = []
        try:
            for url, name, folder, unpack, progress, expected in (
                (
                    TOOL_URL.format(system),
                    "tool",
                    new,
                    lambda f, dest: unpack_tool(f, dest, system),
                    tool_progress,
                    {},
                ),
                (
                    MODEL_URL,
                    "model",
                    tmp / "model",
                    unpack_model,
                    model_progress,
                    {"size": MODEL_SIZE, "sha256": MODEL_SHA256},
                ),
            ):
                archive = tmp / f"{name}.tar.bz2"
                job = _Unpacking(archive, folder, unpack, cancelled)
                jobs.append(job)
                _get(
                    url,
                    archive,
                    on_progress and progress,
                    cancelled,
                    on_restart=job.restart,
                    **expected,
                )
                job.source.complete.set()  # only now: the size and the checksum have passed
            print("Unpacking…")
            _finish(jobs, on_unpack, cancelled)
        finally:
            for job in jobs:
                job.stop()
        (tmp / "model" / "model.onnx").rename(new / "model.onnx")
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
