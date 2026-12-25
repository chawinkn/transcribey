"""Downloads started from the page: one at a time, the rest wait in line."""

import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from . import diarize, fetch, install_diarizer, models, nvidia

DIARIZER = "diarizer"
NVIDIA = "nvidia"
PART = ".part-"
SPARE = 200_000_000
STALE = 3600  # seconds without a write before a leftover is nobody's
ACTIVE = ("waiting", "downloading", "checking", "unpacking", "converting")


def _discard(path):
    """Delete a folder or file; a link or junction is removed, never followed."""
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        else:
            try:
                os.rmdir(path)  # a Windows junction, which rmtree leaves in place
            except OSError:
                shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def _check_space(folder, total):
    free = shutil.disk_usage(folder).free
    if free < total + SPARE:
        raise OSError(
            f"not enough free disk space: this needs {(total + SPARE) / 1e9:.1f} GB, "
            f"and {free / 1e9:.1f} GB is free"
        )


class Installs:
    def __init__(self, data_dir, job):
        self.data, self.job = Path(data_dir).resolve(), job
        self._lock = threading.Lock()
        self._items = {}
        self._queue = queue.Queue()
        self._thread = None
        self._clean()

    def status(self):
        with self._lock:
            return {
                name: {k: item[k] for k in ("phase", "got", "total", "error")}
                for name, item in self._items.items()
            }

    def add(self, name):
        """Put a download in line; why not, or None."""
        with self._lock:
            if name == DIARIZER:
                state = diarize.diarizer_state(self.data)
                if state == "unsupported":
                    return "Speaker splitting is not available for this computer"
                total = diarize.SIZE
            elif name == NVIDIA:
                state, total = nvidia.state(self.data), nvidia.SIZE
                if state not in ("installed", "missing"):
                    return "The NVIDIA files are not for this computer"
            else:
                model = models.MODEL_INFO.get(name)
                if not model:
                    return "Unknown model"
                state = models.model_state(self.data, name)
                total = models.download_size(model)
            if self._in_line(name):
                return "Already downloading"
            if state == "installed":
                return "Already installed"
            item = dict(phase="waiting", got=0, total=total, error=None, stop=threading.Event())
            self._items[name] = item
            self._queue.put((name, item))
            if not self._thread:
                self._thread = threading.Thread(target=self._work, daemon=True)
                self._thread.start()

    def cancel(self, name):
        """Stop a download or take it out of the line; why not, or None."""
        if name not in (DIARIZER, NVIDIA) and name not in models.MODEL_INFO:
            return "Unknown model"
        with self._lock:
            item = self._items.get(name)
            if item:
                item["stop"].set()
                if item["phase"] == "waiting":
                    item["phase"] = "cancelled"

    def remove(self, name):
        """Delete a model, speaker splitting or the NVIDIA files from the data folder; why not,
        or None."""
        if name == NVIDIA:
            return self._remove_nvidia()
        if name == DIARIZER:
            return self._remove_diarizer()
        if name not in models.MODEL_INFO:
            return "Unknown model"
        with self._lock:
            if self._in_line(name):
                return "Stop the download first"
            if not models.removable(self.data, name):
                return "This model cannot be deleted"
            folder = models.model_dir(self.data, name)
            aside = folder.with_name(f"{PART}removed-{name}")
            _discard(aside)
            try:
                # renamed first, so a stop halfway never leaves half a model that looks installed
                if not self.job.unless_using(folder, lambda: folder.rename(aside)):
                    return "Stop the transcription first"
            except OSError as e:
                return f"Could not delete the model: {e}"
            _discard(aside)
            self._items.pop(name, None)

    def _remove_nvidia(self):
        with self._lock:
            if self._in_line(NVIDIA):
                return "Stop the download first"
            files = nvidia.folder(self.data)
            aside = self.data / f"{PART}{NVIDIA}-removed"
            _discard(aside)
            try:
                if not self.job.unless_busy(lambda: files.rename(aside)):
                    return "Stop the transcription first"
            except OSError as e:
                return f"Could not delete the NVIDIA files. Close Transcribey and try again: {e}"
            _discard(aside)
            self._items.pop(NVIDIA, None)

    def _remove_diarizer(self):
        with self._lock:
            if self._in_line(DIARIZER):
                return "Stop the download first"
            if not diarize.removable(self.data):
                return "Speaker splitting cannot be deleted"
            folder = diarize.diarizer_dir(self.data)
            aside = self.data / f"{PART}{DIARIZER}-removed"
            _discard(aside)
            try:
                # renamed first: an open file stops the whole delete, or none of it
                if not self.job.unless_splitting(lambda: folder.rename(aside)):
                    return "Stop the transcription first"
            except OSError as e:
                return f"Could not delete speaker splitting. Close Transcribey and try again: {e}"
            _discard(aside)
            self._items.pop(DIARIZER, None)

    def close(self):
        with self._lock:
            for item in self._items.values():
                item["stop"].set()
                if item["phase"] == "waiting":
                    item["phase"] = "cancelled"
        if self._thread:
            self._queue.put(None)
            self._thread.join(5)

    def _in_line(self, name):
        return self._items.get(name, {}).get("phase") in ACTIVE

    def _clean(self):
        """Remove what a killed download or delete left behind. On a drive without locks, another
        copy of the app may share the folder, so what it still writes to stays."""
        parts = (self.data / "models").glob(PART + "*")
        others = (p for n in (DIARIZER, NVIDIA) for p in self.data.glob(f"{PART}{n}-*"))
        for left in [*parts, *others]:
            try:
                written = max(p.lstat().st_mtime for p in (left, *left.rglob("*")))
            except OSError:  # it changes under us: someone is working in it
                continue
            if time.time() - written > STALE:
                _discard(left)

    def _work(self):
        while True:
            entry = self._queue.get()
            if entry is None:
                return
            name, item = entry
            with self._lock:
                if item["phase"] != "waiting":
                    continue
                item["phase"] = "downloading"
            phase, error = "done", None
            try:
                if name == DIARIZER:
                    self._diarizer(item)
                elif name == NVIDIA:
                    self._nvidia(item)
                else:
                    self._model(name, item)
            except fetch.Cancelled:
                phase = "cancelled"
            except Exception as e:  # the worker outlives any failed download
                if item["stop"].is_set():
                    phase = "cancelled"
                else:
                    phase = "error"
                    error = str(e) if isinstance(e, OSError) else f"{type(e).__name__}: {e}"
            if error:
                error = error[:1].upper() + error[1:]  # the page shows it as a sentence
            with self._lock:
                item.update(phase=phase, error=error)
                if phase == "done":
                    item["got"] = item["total"]

    def _progress(self, item, got, total):
        with self._lock:
            item.update(got=got, total=total, phase="checking" if got >= total else "downloading")

    def _unpacking(self, item, got, total):
        with self._lock:
            item.update(got=got, total=total, phase="unpacking")

    def _diarizer(self, item):
        self.data.mkdir(parents=True, exist_ok=True)
        _check_space(self.data, diarize.NEED)
        install_diarizer.install(
            self.data,
            diarize.platform_name(),
            on_progress=lambda got, total: self._progress(item, got, total),
            cancelled=item["stop"].is_set,
            prefix=PART + DIARIZER + "-",
            on_unpack=lambda got, total: self._unpacking(item, got, total),
        )

    def _nvidia(self, item):
        self.data.mkdir(parents=True, exist_ok=True)
        _check_space(self.data, nvidia.NEED)
        with tempfile.TemporaryDirectory(dir=self.data, prefix=f"{PART}{NVIDIA}-") as tmp:
            package, new = Path(tmp) / "package.whl", Path(tmp) / "new"
            fetch.download(
                nvidia.URL,
                package,
                sha256=nvidia.SHA256,
                size=nvidia.SIZE,
                on_progress=lambda got, total: self._progress(item, got, total),
                cancelled=item["stop"].is_set,
            )
            new.mkdir()
            written, total = 0, sum(size for _, size in nvidia.FILES.values())
            self._unpacking(item, written, total)
            with zipfile.ZipFile(package) as archive:
                for file, (member, _) in nvidia.FILES.items():
                    with archive.open(member) as src, open(new / file, "wb") as dst:
                        while chunk := src.read(1 << 20):
                            if item["stop"].is_set():
                                raise fetch.Cancelled()
                            dst.write(chunk)
                            written += len(chunk)
                            self._unpacking(item, written, total)
            final = nvidia.folder(self.data)
            _discard(final)  # only an incomplete folder can be here
            new.rename(final)

    def _model(self, name, item):
        model = models.MODEL_INFO[name]
        source, total = model["source"], models.download_size(model)
        convert = model.get("convert")
        final = models.model_dir(self.data, name)
        final.parent.mkdir(parents=True, exist_ok=True)
        _check_space(final.parent, total + (model["size"] if convert else 0))
        with tempfile.TemporaryDirectory(dir=final.parent, prefix=PART) as tmp:
            new = Path(tmp) / "new"
            new.mkdir()
            done = 0
            for file, (size, sha256) in source["files"].items():
                fetch.download(
                    f"https://huggingface.co/{source['repo']}/resolve/{source['revision']}/{file}",
                    new / file,
                    sha256=sha256,
                    size=size,
                    on_progress=lambda got, _, done=done: self._progress(item, done + got, total),
                    cancelled=item["stop"].is_set,
                )
                done += size
            if convert:
                new = self._convert(item, new, Path(tmp) / "converted")
            if item["stop"].is_set():
                raise fetch.Cancelled()
            _discard(final)  # only an incomplete folder can be here
            new.rename(final)

    def _convert(self, item, src, dst):
        """In a process of its own, which gives its memory back and can be stopped at once."""
        with self._lock:
            item["phase"] = "converting"
        if getattr(sys, "frozen", False):  # the packaged app has no python -m
            args = [sys.executable, "--convert", str(src), str(dst)]
        else:
            module = "transcribey.convert_weights"
            args = [sys.executable, "-X", "utf8", "-m", module, str(src), str(dst)]
        package = Path(__file__).resolve().parents[1]  # -m imports from the working directory first
        try:
            if diarize.run(args, package, item["stop"].is_set, "converting failed") is None:
                raise fetch.Cancelled()
        except RuntimeError as e:
            raise OSError(  # an OSError is shown without its type
                "the model could not be converted. This needs about 4 GB of free memory, "
                f"so close other programs and try again. Details: {e}"
            ) from None
        return dst
