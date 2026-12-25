import copy
import errno
import io
import json
import os
import re
import shutil
import tempfile
import threading
import time
import weakref
import zipfile
import zlib
from pathlib import Path

AUDIO_EXT = {".flac", ".wav", ".mp3", ".ogg", ".oga", ".opus", ".m4a", ".aac", ".webm", ".mp4"}
MIME = {
    ".flac": "audio/flac",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".webm": "audio/webm",
    ".mp4": "audio/mp4",
}


def hms(t):
    t = max(0, int(t))
    return (
        f"{t // 3600:d}:{t % 3600 // 60:02d}:{t % 60:02d}"
        if t >= 3600
        else f"{t // 60:02d}:{t % 60:02d}"
    )


def srt_time(t):
    ms = int(round(t * 1000))
    return (
        f"{ms // 3600000:02d}:{ms % 3600000 // 60000:02d}:{ms % 60000 // 1000:02d},{ms % 1000:03d}"
    )


# The lowest word probability is the best sign of a wrong Line; under 0.3 tags about one Line in
# eight on Thai meetings.
UNSURE_WORD_PROB = 0.3


def unsure_spans(text, words):
    """[start, end) character spans in text of the words under UNSURE_WORD_PROB, found in order;
    touching ones merge."""
    spans, pos = [], 0
    for w in words:
        piece = w["text"].strip()
        i = text.find(piece, pos) if piece else -1
        if i < 0:
            continue
        pos = i + len(piece)
        if w["prob"] < UNSURE_WORD_PROB:
            if spans and spans[-1][1] == i:  # Thai word pieces touch: show them as one word
                spans[-1][1] = pos
            else:
                spans.append([i, pos])
    return spans


LINE_MAX_CPS = 30.0  # faster than anyone speaks
MISSED_MIN_SECONDS, MISSED_MAX_CPS = (
    4.0,
    2.0,
)  # a Line this long and this empty has swallowed speech


def repeats(text):
    """A phrase of 4+ characters repeated 4+ times in a row."""
    return bool(re.search(r"(.{4,}?)\1{3,}", re.sub(r"\s+", "", text)))


def foreign_letters(text):
    """Letters that are neither Thai nor Latin. Latin: Basic through Extended-B (U+024F) plus
    Extended Additional (U+1E00-1EFF, Vietnamese)."""
    return any(
        ch.isalpha()
        and not ("\u0e00" <= ch <= "\u0e7f" or ch <= "\u024f" or "\u1e00" <= ch <= "\u1eff")
        for ch in text
    )


def too_fast(text, start, end):
    chars = len(re.sub(r"\s+", "", text))
    return chars >= 20 and chars / max(end - start, 0.01) > LINE_MAX_CPS


def too_slow(text, start, end):
    return (
        end - start >= MISSED_MIN_SECONDS
        and len(re.sub(r"\s+", "", text)) / (end - start) < MISSED_MAX_CPS
    )


def review_flags(line):
    """reasons: why the Line is unsure, in a fixed order; empty once the text differs from what the
    model wrote (edited, which includes Lines typed in by hand). Every rule runs on the current
    text and times, so a rule change applies to old Lines too (a stored "suspect" from older runs
    is ignored). "missed speech" comes last: a Line of 4 s or more with under 2 characters per
    second. mixed: Thai with English. unsure_words: character spans in the text."""
    text, words = line["text"], line.get("words")
    edited = text != line.get("orig", text)
    spans = [] if edited or not words else unsure_spans(text, words)
    reasons = []
    if not edited:
        if spans:
            reasons.append("unsure word")
        start, end = line.get("start", 0), line.get("end", 0)
        reasons += [
            r
            for hit, r in [
                (repeats(text), "repeated phrase"),
                (foreign_letters(text), "foreign letters"),
                (too_fast(text, start, end), "timing"),
            ]
            if hit
        ]
        if text.strip() and too_slow(text, start, end):
            reasons.append("missed speech")
    return {
        "edited": edited,
        "unsure_words": spans,
        "reasons": reasons,
        "unsure": bool(reasons),
        "mixed": bool(re.search(r"[\u0e00-\u0e7f]", text))
        and len(re.findall(r"[A-Za-z]", text)) >= 2,
    }


MISSED_MIN_VOICE = 2.0  # seconds of voice with no Line over it that count as Missed speech


def missed_stretches(speech, spans):
    """Parts of the voice stretches [start, end] that no span covers, kept when MISSED_MIN_VOICE
    or longer."""
    out, spans = [], sorted(spans)

    def keep(a, b):
        if round(b - a, 2) >= MISSED_MIN_VOICE:
            out.append({"start": round(a, 2), "end": round(b, 2)})

    for start, end in speech:
        pos = start
        for s, e in spans:
            if e <= pos:
                continue
            if s >= end:
                break
            keep(pos, s)
            pos = max(pos, e)
        keep(pos, end)
    return out


# Some models time a word piece with start == end, which would overlap nothing.
MIN_SPAN = 0.02


def overlap(a, b, c, d):
    return max(0.0, min(max(b, a + MIN_SPAN), max(d, c + MIN_SPAN)) - max(a, c))


def speaker_for(start, end, turns, previous=None):
    """Who of the turns [start, end, who] overlaps the interval the longest. With no overlap:
    previous if given, else who of the nearest turn. turns must not be empty when previous is
    None."""
    total = {}
    for a, b, who in turns:
        o = overlap(start, end, a, b)
        if o > 0:
            total[who] = total.get(who, 0.0) + o
    if total:
        return max(total, key=total.get)
    if previous is not None:
        return previous
    return min(turns, key=lambda t: max(t[0] - end, start - t[1]))[2]


def _numbers(*xs):
    return all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in xs)


def _migrate(d):
    """A project saved as one object per file (no "recordings"): each becomes a Recording with the
    same id, and a Speaker of the same name who says all its Lines."""
    seq = d.get("seq", len(d["lines"]))
    recordings, speakers, by = [], [], {}
    for old in d["speakers"]:
        seq += 1
        by[old["id"]] = pid = f"p{seq}"
        speakers.append({"id": pid, "name": old["name"]})
        recordings.append({**old, "split": False, "speaker": pid})
    lines = [{**ln, "rec": ln["spk"], "spk": by.get(ln["spk"], ln["spk"])} for ln in d["lines"]]
    return {"recordings": recordings, "speakers": speakers, "lines": lines, "seq": seq}


# The temporary audio copy speaker splitting writes into <data>/diarizer/.
SPLIT_PREFIX = "split-"


def remove_split_audio(data_dir):
    """Delete the audio copies an interrupted speaker split left behind."""
    for f in (Path(data_dir) / "diarizer").glob(SPLIT_PREFIX + "*.wav"):
        try:
            f.unlink(missing_ok=True)
        except OSError:
            pass  # a locked or odd file must not stop startup or Start over


def speaker_name_from(filename):
    stem = Path(filename).stem
    return re.sub(r"^\d+[-_ ]+", "", stem) or stem  # Craig names files "1-name.flac"


def file_names(names, ext):
    """One file name per name: the characters Windows and macOS refuse become "_", the name is cut
    to 80 characters, and no two are equal without case."""
    out, taken = [], set()
    for name in names:
        base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)[:80].strip(". ") or "recording"
        file, n = f"{base}.{ext}", 2
        while file.casefold() in taken:
            file, n = f"{base} ({n}).{ext}", n + 1
        taken.add(file.casefold())
        out.append(file)
    return out


def transcript(kind, lines, names):
    """The text of one downloaded file, and its content type."""
    if kind == "txt":
        return "\n".join(
            f"[{hms(ln['start'])}] {names.get(ln['spk'], '?')}: {ln['text']}" for ln in lines
        ) + "\n", "text/plain"
    if kind == "srt":
        out = [
            f"{i}\n{srt_time(ln['start'])} --> {srt_time(max(ln['end'], ln['start'] + 0.3))}\n"
            f"{names.get(ln['spk'], '?')}: {ln['text']}\n"
            for i, ln in enumerate(lines, 1)
        ]
        return "\n".join(out), "text/plain"
    data = [
        {
            "speaker": names.get(ln["spk"], "?"),
            "start": ln["start"],
            "end": ln["end"],
            "text": ln["text"],
            "reviewed": ln["ok"],
        }
        for ln in lines
    ]
    return json.dumps(data, ensure_ascii=False, indent=1), "application/json"


def probe_duration(path):
    """Length in seconds, or None when the file does not say (streamed FLAC from Craig often
    doesn't)."""
    try:
        import av

        with av.open(str(path)) as c:
            if c.duration:
                return c.duration / 1_000_000
            st = c.streams.audio[0]
            if st.duration and st.time_base:
                return float(st.duration * st.time_base)
    except Exception:
        pass
    return None


class FolderInUse(RuntimeError):
    """Another process has the data folder."""


LOCK_NAME = "transcribey.lock"
LOCK_WAIT = 2.0  # a copy that just ended can hold its lock a moment longer on Windows
_locks = weakref.WeakValueDictionary()  # one per folder, shared by the Projects of this process
UPLOAD_PREFIX = "transcribey-upload-"  # the temporary files and folders of an upload
DELETE_LATER = "delete-later.json"  # names of audio copies that could not be deleted
DELETE_WAIT = 2.0  # Windows holds a file open while it is being sent to the player


def _remove_interrupted_uploads(folder):
    """Only for the holder of the lock: nobody else can then be writing them."""
    for left in folder.glob(UPLOAD_PREFIX + "*"):
        try:
            if left.is_dir() and not left.is_symlink():
                shutil.rmtree(left)
            else:
                left.unlink()
        except OSError:
            pass  # a locked or odd file must not stop startup


def _lock_file(fd):
    """Raise OSError at once when another process holds the file. The system drops the lock when
    the process ends, however it ends."""
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


class _FolderLock:
    def __init__(self, folder):
        fd = os.open(folder / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o666)
        end = time.monotonic() + LOCK_WAIT
        while True:
            try:
                _lock_file(fd)
                _remove_interrupted_uploads(folder)
                break
            except OSError as e:
                if e.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    # some network drives have no locks; they must still open
                    print(f"Could not lock {folder} ({e}). Run only one Transcribey on it.")
                    break
                if time.monotonic() > end:
                    os.close(fd)
                    raise FolderInUse(
                        f"Another Transcribey is already using {folder}. Use that one, or close it "
                        "and start again. To run two at once, give each its own folder with --data."
                    ) from None
                time.sleep(0.1)
        weakref.finalize(self, os.close, fd)


def lock_folder(folder):
    """The lock on a data folder, held for as long as the returned object lives."""
    folder.mkdir(parents=True, exist_ok=True)
    key = os.path.realpath(folder)
    lock = _locks.get(key)
    if lock is None:
        lock = _locks[key] = _FolderLock(folder)
    return lock


class Project:
    def __init__(self, data_dir):
        self.dir = Path(data_dir)
        self._lock = threading.RLock()
        self._p = {"recordings": [], "speakers": [], "lines": [], "seq": 0, "separate": False}
        self._backup_due = False
        self.notice = None  # what the user must be told about the saved project
        self._folder_lock = lock_folder(self.dir)
        f = self.dir / "project.json"
        try:
            d = json.loads(f.read_bytes().decode("utf-8"))
            if "recordings" not in d:
                self._p = {**_migrate(d), "separate": False}
                self._backup_due = True
            else:
                self._p = {
                    "recordings": d["recordings"],
                    "speakers": d["speakers"],
                    "lines": d["lines"],
                    "seq": d.get("seq", len(d["lines"])),
                    "separate": d.get("separate") is True,
                }
            self._check_shape()
        except FileNotFoundError:
            pass
        except OSError:
            raise  # the file may be fine, so starting empty could lose it
        except Exception as e:
            self._p = {"recordings": [], "speakers": [], "lines": [], "seq": 0, "separate": False}
            self._backup_due = False
            self._set_aside(f, e)
        if self._delete_later():
            self._delete_audio([])

    def _delete_later(self):
        try:
            names = json.loads((self.dir / DELETE_LATER).read_bytes())
            return [n for n in names if isinstance(n, str) and Path(n).name == n]
        except (OSError, ValueError, TypeError):
            return []

    def _delete_audio(self, files):
        """Delete these audio copies and those that an earlier try left. The audio folder when one
        is still there, which a later call deletes; else None. It does not raise."""
        listed = {r["file"] for r in self._p["recordings"]}
        left = [n for n in dict.fromkeys(self._delete_later() + files) if n not in listed]
        end = time.monotonic() + DELETE_WAIT
        while True:
            still = []
            for name in left:
                try:
                    (self.dir / "audio" / name).unlink(missing_ok=True)
                except OSError:
                    still.append(name)
            left = still
            if not left or time.monotonic() >= end:
                break
            time.sleep(0.1)
        try:
            if left:
                (self.dir / DELETE_LATER).write_text(json.dumps(left), encoding="utf-8")
            else:
                (self.dir / DELETE_LATER).unlink(missing_ok=True)
        except OSError as e:
            print(f"Could not note the audio copies to delete later: {e}")
        return str(self.dir / "audio") if left else None

    def _check_shape(self):
        """Raise when valid JSON is not a project: a list or a field the app needs is missing, or
        the page's state cannot be made from it. Not a full check."""
        for part, keys in (
            ("recordings", ("id", "name", "file", "split")),
            ("speakers", ("id", "name")),
            ("lines", ("id", "rec", "spk", "start", "end", "text", "ok")),
        ):
            if not isinstance(self._p[part], list):
                raise TypeError(f"{part} is not a list")
            for item in self._p[part]:
                for key in keys:
                    item[key]
        self._p["seq"] + 0
        self.state()

    def _set_aside(self, f, error):
        """Keep a damaged project file under a new name, out of the way of the next save."""
        stem = f"project.broken-{time.strftime('%Y%m%d-%H%M%S')}"
        kept, n = self.dir / f"{stem}.json", 2
        while kept.exists():
            kept, n = self.dir / f"{stem}-{n}.json", n + 1
        os.replace(f, kept)
        self.notice = (
            "The saved project could not be read, so this is a new, empty one. The old file is "
            f"kept as {kept.name} in {self.dir}, "
            "and the audio copies are still in its audio folder."
        )
        print(f"{self.notice} ({error})")

    def _save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        f = self.dir / "project.json"
        if self._backup_due:
            backup = self.dir / "project.v1.json"
            if not backup.exists():
                part = self.dir / "project.v1.tmp"
                shutil.copyfile(f, part)
                os.replace(part, backup)
            self._backup_due = False
        tmp = f.with_suffix(".tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as out:
                out.write(json.dumps(self._p, ensure_ascii=False))
                out.flush()
                os.fsync(out.fileno())  # or a power cut can leave an empty file in its place
            os.replace(tmp, f)
        finally:
            tmp.unlink(missing_ok=True)

    def _new_id(self, prefix):
        self._p["seq"] += 1
        return f"{prefix}{self._p['seq']}"

    def _speaker(self, pid):
        return next((s for s in self._p["speakers"] if s["id"] == pid), None)

    def _recording(self, rid):
        return next((r for r in self._p["recordings"] if r["id"] == rid), None)

    def _line(self, line_id):
        return next((ln for ln in self._p["lines"] if ln["id"] == line_id), None)

    def _lines_of(self, rid):
        return [ln for ln in self._p["lines"] if ln["rec"] == rid]

    def _add_speaker(self, name):
        pid = self._new_id("p")
        self._p["speakers"].append({"id": pid, "name": name})
        return pid

    def _free_name(self, base, own=None):
        """base, else "base (2)" and so on: a name no Speaker but own has."""
        taken = {s["name"] for s in self._p["speakers"] if s["id"] != own}
        name, n = base, 2
        while name in taken:
            name, n = f"{base} ({n})", n + 1
        return name

    def _numbered_speaker(self):
        taken, n = {s["name"] for s in self._p["speakers"]}, 1
        while f"Speaker {n}" in taken:
            n += 1
        return self._add_speaker(f"Speaker {n}")

    def _prune(self, keep=()):
        """Drop every Speaker who says no Line and is no Recording's speaker."""
        used = {ln["spk"] for ln in self._p["lines"]} | set(keep)
        used |= {r.get("speaker") for r in self._p["recordings"]}
        self._p["speakers"] = [s for s in self._p["speakers"] if s["id"] in used]

    def _split_turns(self, rec):
        return (rec.get("turns") or []) if rec["split"] else []

    def _move_turns(self, rec, start, end, source, into):
        """Inside [start, end], what the turns gave source belongs to into."""
        if not rec.get("turns"):
            return
        turns = [[start, end, into]]
        for a, b, who in rec["turns"]:
            if who != source or b <= start or a >= end:
                turns.append([a, b, who])
                continue
            if a < start:
                turns.append([a, start, who])
            if b > end:
                turns.append([end, b, who])
        rec["turns"] = sorted(turns, key=lambda t: t[0])

    def _choose_speaker(self, rec, start, end, lines):
        """The Speaker for a stretch of a Recording: by its stored turns, else its one speaker,
        else whoever says the nearest of lines, else a new one. Turns of a Speaker who is gone
        pass to one new Speaker, never to another person."""
        turns = self._split_turns(rec)
        if turns:
            pid = speaker_for(start, end, turns)
            if not self._speaker(pid):
                gone, pid = pid, self._numbered_speaker()
                for turn in turns:
                    if turn[2] == gone:
                        turn[2] = pid
            return pid
        if rec.get("speaker"):
            return rec["speaker"]
        if lines:
            return min(lines, key=lambda ln: max(ln["start"] - end, start - ln["end"]))["spk"]
        return self._numbered_speaker()

    def _sorted_lines(self):
        order = {r["id"]: i for i, r in enumerate(self._p["recordings"])}

        def place(ln):
            i = order.get(ln["rec"], 0)
            return (i, ln["start"]) if self._p["separate"] else (ln["start"], i)

        return sorted(self._p["lines"], key=place)

    def state(self):
        """Each Line carries its review flags; a Recording is "touched" when a Line of it was
        reviewed, edited, deleted or moved to another Speaker since the model wrote it, and has
        its Missed speech stretches."""
        with self._lock:
            st = copy.deepcopy(
                {
                    "recordings": self._p["recordings"],
                    "speakers": self._p["speakers"],
                    "lines": self._sorted_lines(),
                    "separate": self._p["separate"],
                }
            )
        for ln in st["lines"]:
            ln.update(review_flags(ln))
        touched = {ln["rec"] for ln in st["lines"] if ln["ok"] or ln["edited"]}
        for rec in st["recordings"]:
            rec.pop("turns", None)
            by_hand = [rec.pop(k, False) for k in ("deleted_by_hand", "moved_by_hand")]
            rec["touched"] = rec["id"] in touched or any(by_hand)
            gone = rec.get("dismissed") or []
            rec["missed"] = [
                m
                for m in missed_stretches(
                    rec.get("speech") or [],
                    [(ln["start"], ln["end"]) for ln in st["lines"] if ln["rec"] == rec["id"]],
                )
                if not any(a <= (m["start"] + m["end"]) / 2 <= b for a, b in gone)
            ]
        return st

    def recording(self, rid):
        with self._lock:
            return copy.deepcopy(self._recording(rid))

    def turns(self, rid):
        """The stored [start, end, Speaker id] turns of a split Recording's last run. A Speaker
        in them may be gone."""
        with self._lock:
            rec = self._recording(rid)
            return copy.deepcopy(self._split_turns(rec)) if rec else []

    def audio(self, rid):
        with self._lock:
            rec = self._recording(rid)
            path = self.dir / "audio" / rec["file"] if rec else None
            mime = MIME.get(rec.get("ext", ""), "application/octet-stream") if rec else None
        return (path, mime) if path and path.exists() else None

    def set_separate(self, on):
        with self._lock:
            self._p["separate"] = on
            self._save()

    def export(self, kind):
        """(text, content type) of the download. With separate conversations and Lines in two or
        more Recordings, (bytes of a .zip with one file per such Recording, "application/zip")."""
        with self._lock:
            L = copy.deepcopy(self._sorted_lines())
            names = {s["id"]: s["name"] for s in self._p["speakers"]}
            separate = self._p["separate"]
            recordings = [(r["id"], r["name"]) for r in self._p["recordings"]]
        parts = [(name, [ln for ln in L if ln["rec"] == rid]) for rid, name in recordings]
        parts = [part for part in parts if part[1]]
        if not separate or len(parts) < 2:
            return transcript(kind, L, names)
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for file, (_, lines) in zip(file_names([name for name, _ in parts], kind), parts):
                z.writestr(file, transcript(kind, lines, names)[0])
        return out.getvalue(), "application/zip"

    def add_upload(self, fileobj, length, name):
        name = Path(name).name or "audio"
        ext = Path(name).suffix.lower()
        (self.dir / "audio").mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=UPLOAD_PREFIX, suffix=f".tmp{ext}")
        tmp = Path(tmp)
        try:
            with os.fdopen(fd, "wb") as f:
                left = length
                while left > 0:
                    chunk = fileobj.read(min(1 << 20, left))
                    if not chunk:
                        raise ValueError(f"{name}: the upload was cut short. Add the file again.")
                    f.write(chunk)
                    left -= len(chunk)
            if ext == ".zip":
                added = self._add_zip(tmp)
                if not added:
                    raise ValueError(f"No audio files were found inside {name}.")
                return added
            if ext not in AUDIO_EXT:
                raise ValueError(f"{name}: not an audio file or .zip")
            return self._register([(tmp, name)])
        except (zipfile.BadZipFile, zlib.error):
            raise ValueError(f"{name} is not a valid .zip file") from None
        finally:
            tmp.unlink(missing_ok=True)

    def _add_zip(self, zip_path):
        """Unpack every track before any is added, so a failure adds none."""
        unpacking = tempfile.TemporaryDirectory(dir=self.dir, prefix=UPLOAD_PREFIX)
        with zipfile.ZipFile(zip_path) as z, unpacking as unpacked:
            members = sorted(
                (
                    m
                    for m in z.infolist()
                    if not m.is_dir()
                    and Path(m.filename).suffix.lower() in AUDIO_EXT
                    and not Path(m.filename).name.startswith(".")
                ),
                key=lambda m: m.filename,
            )
            files = []
            for i, m in enumerate(members):
                track = Path(unpacked) / f"{i}{Path(m.filename).suffix.lower()}"
                with z.open(m) as fin, open(track, "wb") as fout:
                    shutil.copyfileobj(fin, fout, 1 << 20)
                files.append((track, Path(m.filename).name))
            return self._register(files)

    def _new_audio_id(self):
        """An id that no audio copy has, not even one that the project no longer lists."""
        while True:
            sid = self._new_id("s")
            waiting = any(Path(n).stem == sid for n in self._delete_later())
            if not waiting and not any((self.dir / "audio").glob(f"{sid}.*")):
                return sid

    def _register(self, files):
        """Move the files [(path, original name)] into audio/ and add a Recording for each, all
        of them or none. The names of the Recordings."""
        files = [(path, name, probe_duration(path)) for path, name in files]
        with self._lock:
            recordings, speakers = list(self._p["recordings"]), list(self._p["speakers"])
            moved, added = [], []
            try:
                for path, original_name, duration in files:
                    sid = self._new_audio_id()
                    dest = self.dir / "audio" / f"{sid}{Path(original_name).suffix.lower()}"
                    os.replace(path, dest)
                    moved.append(dest)
                    base = name = speaker_name_from(original_name)
                    taken = {x["name"] for x in self._p["recordings"] + self._p["speakers"]}
                    n = 2
                    while name in taken:
                        name, n = f"{base} ({n})", n + 1
                    self._p["recordings"].append(
                        {
                            "id": sid,
                            "name": name,
                            "file": dest.name,
                            "ext": dest.suffix.lower(),
                            "duration": duration,
                            "source": original_name,
                            "split": False,
                            "speaker": self._add_speaker(name),
                        }
                    )
                    added.append(name)
                if added:
                    self._save()
            except BaseException:
                self._p["recordings"], self._p["speakers"] = recordings, speakers
                for dest in moved:
                    dest.unlink(missing_ok=True)
                raise
        return added

    def edit_lines(self, updates):
        with self._lock:
            by = {ln["id"]: ln for ln in self._p["lines"]}
            new = None
            for u in updates:
                ln = by.get(u.get("id"))
                if not ln:
                    continue
                if isinstance(u.get("text"), str):
                    ln["text"] = u["text"]
                if isinstance(u.get("ok"), bool):
                    ln["ok"] = u["ok"]
                for k in ("start", "end"):
                    if isinstance(u.get(k), (int, float)) and u[k] >= 0:
                        ln[k] = round(float(u[k]), 2)
                pid = u.get("spk")
                if pid == "new":
                    pid = new = new or self._numbered_speaker()
                if self._speaker(pid) and pid != ln["spk"]:
                    rec = self._recording(ln["rec"])
                    if rec:
                        rec["moved_by_hand"] = True
                        self._move_turns(rec, ln["start"], ln["end"], ln["spk"], pid)
                    ln["spk"] = pid
            self._prune()
            self._save()

    def _blank_line(self, rid, pid, start, end):
        line = {
            "id": self._new_id("l"),
            "rec": rid,
            "spk": pid,
            "start": start,
            "end": end,
            "text": "",
            "orig": "",
            "conf": None,
            "ok": False,
        }
        self._p["lines"].append(line)
        self._save()
        return dict(line)

    def add_line_after(self, line_id):
        with self._lock:
            after = self._line(line_id)
            if not after:
                return None
            return self._blank_line(
                after["rec"], after["spk"], after["end"], round(after["end"] + 2, 2)
            )

    def add_line_at(self, rid, start, end):
        with self._lock:
            rec = self._recording(rid)
            if not rec or not _numbers(start, end) or not 0 <= start < end:
                return None
            pid = self._choose_speaker(rec, start, end, self._lines_of(rid))
            return self._blank_line(rid, pid, round(float(start), 2), round(float(end), 2))

    def dismiss_missed(self, rid, start, end):
        with self._lock:
            rec = self._recording(rid)
            if rec and _numbers(start, end):
                rec.setdefault("dismissed", []).append([start, end])
                self._save()

    def delete_line(self, line_id):
        with self._lock:
            line = self._line(line_id)
            if not line:
                return
            self._p["lines"].remove(line)
            rec = self._recording(line["rec"])
            if rec and line.get("orig"):
                rec["deleted_by_hand"] = True
            if rec and not self._lines_of(rec["id"]):
                rec.pop("run", None)
            self._prune()
            self._save()

    def rename_speaker(self, pid, name):
        with self._lock:
            sp = self._speaker(pid)
            if sp and isinstance(name, str) and name.strip():
                sp["name"] = name.strip()
                self._save()

    def merge_speakers(self, source, into):
        """Every Line, Recording and stored turn of source moves to into; source disappears."""
        with self._lock:
            if source == into or not self._speaker(source) or not self._speaker(into):
                return
            for ln in self._p["lines"]:
                if ln["spk"] == source:
                    ln["spk"] = into
                    rec = self._recording(ln["rec"])
                    if rec and "turns" in rec:
                        rec["moved_by_hand"] = True
            for rec in self._p["recordings"]:
                if rec.get("speaker") == source:
                    rec["speaker"] = into
                for turn in rec.get("turns") or []:
                    if turn[2] == source:
                        turn[2] = into
            self._prune()
            self._save()

    def update_recording(self, rid, **changes):
        """Change only the keys given: name, split, speaker (only when not split; "new" makes one
        named after the Recording). Lines keep their Speaker when split changes, until the next
        run."""
        with self._lock:
            rec = self._recording(rid)
            if not rec:
                return
            name = changes.get("name")
            if isinstance(name, str) and name.strip():
                self._rename_recording(rec, name.strip())
            pid = changes.get("speaker")
            split = changes.get("split")
            if isinstance(split, bool) and split != rec["split"]:
                rec["split"] = split
                rec["speaker"] = None if split or pid == "new" else self._one_speaker_of(rec)
            new = pid == "new" and not rec["split"]
            if new:
                pid = self._add_speaker("")
            if not rec["split"] and self._speaker(pid):
                rec["speaker"] = pid
                for ln in self._lines_of(rid):
                    ln["spk"] = pid
                for turn in rec.get("turns") or []:
                    turn[2] = pid
            self._prune()
            if new:
                self._speaker(pid)["name"] = self._free_name(rec["name"], pid)
            self._save()

    def _one_speaker_of(self, rec):
        """The Speaker who says all the Recording's Lines, else a new one named after it."""
        said_by = {ln["spk"] for ln in self._lines_of(rec["id"])}
        if len(said_by) == 1:
            return said_by.pop()
        return self._add_speaker(self._free_name(rec["name"]))

    def _rename_recording(self, rec, name):
        sp = self._speaker(rec.get("speaker"))
        if (
            sp
            and sp["name"] == rec["name"]
            and not any(
                r is not rec and r.get("speaker") == sp["id"] for r in self._p["recordings"]
            )
            and not any(ln["spk"] == sp["id"] and ln["rec"] != rec["id"] for ln in self._p["lines"])
        ):
            sp["name"] = self._free_name(name, sp["id"])
        rec["name"] = name

    def remove_recording(self, rid):
        """The audio folder when the audio copy could not be deleted yet, else None."""
        with self._lock:
            rec = self._recording(rid)
            if not rec:
                return
            self._p["recordings"] = [r for r in self._p["recordings"] if r["id"] != rid]
            self._p["lines"] = [ln for ln in self._p["lines"] if ln["rec"] != rid]
            self._prune()
            self._save()
            return self._delete_audio([rec["file"]])

    def replace_lines(self, rid, segments, duration=None, run=None, speech=None, turns=None):
        """The full run of a Recording. turns is None for a Recording that is one person; else
        [start, end, cluster] from the split run, and each segment carries its cluster in
        "who"."""
        with self._lock:
            rec = self._recording(rid)
            if not rec:
                return
            if duration is not None:
                rec["duration"] = duration
            if run is not None:
                rec["run"] = run
            if speech is not None:
                rec["speech"] = speech
            rec.pop("deleted_by_hand", None)
            rec.pop("moved_by_hand", None)
            rec.pop("dismissed", None)
            old = self._lines_of(rid)
            self._p["lines"] = [ln for ln in self._p["lines"] if ln["rec"] != rid]
            if turns is None:
                rec.pop("turns", None)
                pid = rec.get("speaker") or self._numbered_speaker() if segments else None
                self._add_lines(rid, segments, lambda s: pid)
            else:
                previous = old if "turns" in rec else []
                by = self._map_clusters(segments, turns, previous)
                self._add_lines(rid, segments, lambda s: by[s.get("who", 0)])
                rec["turns"] = [[a, b, by[who]] for a, b, who in turns if who in by]
            self._prune()
            self._save()

    def _map_clusters(self, segments, turns, previous):
        """{cluster: Speaker id} for the clusters that say a segment: the Speakers of the previous
        Lines, one to one by largest overlap in time, so typed names survive; else new ones."""
        clusters = list(dict.fromkeys(s.get("who", 0) for s in segments))
        known = {s["id"] for s in self._p["speakers"]}
        scores = []
        for c in clusters:
            spans = [(a, b) for a, b, who in turns if who == c] or [
                (s["start"], s["end"]) for s in segments if s.get("who", 0) == c
            ]
            total = {}
            for ln in previous:
                o = sum(overlap(a, b, ln["start"], ln["end"]) for a, b in spans)
                if o > 0 and ln["spk"] in known:
                    total[ln["spk"]] = total.get(ln["spk"], 0.0) + o
            scores += [(o, c, pid) for pid, o in total.items()]
        by = {}
        for _, c, pid in sorted(scores, key=lambda x: -x[0]):
            if c not in by and pid not in by.values():
                by[c] = pid
        self._prune(keep=by.values())
        for c in clusters:
            if c not in by:
                by[c] = self._numbered_speaker()
        return by

    def replace_stretch(self, rid, start, end, segments):
        """Swap this Recording's Lines whose midpoint is in [start, end] for the new ones whose
        midpoint is too; everything else, and the Recording's run, speech and dismissed stretches,
        stays. A segment's "who" is a Speaker id, from the stored turns."""

        def inside(ln):
            return start <= (ln["start"] + ln["end"]) / 2 <= end

        with self._lock:
            rec = self._recording(rid)
            if not rec:
                return
            old = self._lines_of(rid)
            self._p["lines"] = [ln for ln in self._p["lines"] if ln["rec"] != rid or not inside(ln)]

            def speaker_of(s):
                if self._speaker(s.get("who")):
                    return s["who"]
                pid = self._choose_speaker(rec, s["start"], s["end"], old)
                if not old:  # the rest of the part stays with the same Speaker
                    old.append({**s, "spk": pid})
                return pid

            self._add_lines(rid, [s for s in segments if inside(s)], speaker_of)
            self._prune()
            self._save()

    def _add_lines(self, rid, segments, speaker_of):
        for s in segments:
            conf = s.get("conf")
            pid = speaker_of(s)
            self._p["lines"].append(
                {
                    "id": self._new_id("l"),
                    "rec": rid,
                    "spk": pid,
                    "start": round(float(s["start"]), 2),
                    "end": round(float(s["end"]), 2),
                    "text": s["text"],
                    "orig": s["text"],
                    "conf": None if conf is None else round(float(conf), 3),
                    "ok": False,
                    "words": [
                        {"text": x["text"], "prob": round(float(x["prob"]), 3)}
                        for x in s.get("words") or []
                    ],
                }
            )

    def set_speech(self, rid, speech):
        with self._lock:
            rec = self._recording(rid)
            if rec:
                rec["speech"] = speech
                self._save()

    def kept_audio(self):
        """The audio folder when it holds files that no Recording lists, which reset() keeps."""
        with self._lock:
            listed = {r["file"] for r in self._p["recordings"]} | set(self._delete_later())
        folder = self.dir / "audio"
        return str(folder) if any(f.name not in listed for f in folder.glob("*")) else None

    def kept_projects(self):
        """The data folder when it holds project files that were set aside, else None."""
        return str(self.dir) if any(self.dir.glob("project.broken-*.json")) else None

    def reset(self):
        """Forget everything. Only removes our own files (project.json, its pre-migration backup,
        the audio copies of the Recordings), not the whole folder. The audio folder when a copy
        could not be deleted yet, else None."""
        with self._lock:
            files = [r["file"] for r in self._p["recordings"]]
            self.notice = None
            self._p.update(recordings=[], speakers=[], lines=[], seq=0, separate=False)
            self._backup_due = False
            (self.dir / "project.json").unlink(missing_ok=True)
            (self.dir / "project.v1.json").unlink(missing_ok=True)
            remove_split_audio(self.dir)
            left = self._delete_audio(files)
            try:
                (self.dir / "audio").rmdir()
            except OSError:
                pass  # it holds audio of a project that was set aside, or a file in use
            return left
