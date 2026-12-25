import math
import multiprocessing
import os
import re
import signal
import threading
import time
import traceback
import weakref
from dataclasses import dataclass
from pathlib import Path

from . import diarize, models, nvidia, project
from .audio import BadAudio
from .audio import frames as audio_frames


def add_nvidia_dll_dirs():
    try:
        import importlib.util

        spec = importlib.util.find_spec("nvidia")
        bases = (
            list(spec.submodule_search_locations)
            if spec and spec.submodule_search_locations
            else []
        )
    except Exception:
        return
    for base in bases:
        if os.name == "nt":
            for d in Path(base).glob("*/bin"):
                try:
                    os.add_dll_directory(str(d))
                except Exception:
                    pass
                os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")
        else:
            import ctypes

            for f in sorted(Path(base).glob("*/lib/lib*.so*")):
                try:
                    ctypes.CDLL(str(f), mode=ctypes.RTLD_GLOBAL)
                except Exception:
                    pass


def cuda_count():
    if os.environ.get("CUDA_VISIBLE_DEVICES") == "-1" or not nvidia.usable():
        return 0
    try:
        import ctranslate2

        return ctranslate2.get_cuda_device_count()
    except Exception:
        return 0


# No hallucination_silence_threshold: on noisy Thai audio it drops most of the real speech.
# PONYTAIL: no_repeat_ngram_size=10 rests on very little audio; retune with more recordings.
DECODE = dict(
    beam_size=5,
    vad_filter=True,
    vad_parameters=dict(min_silence_duration_ms=500),
    condition_on_previous_text=False,
    word_timestamps=True,
    no_repeat_ngram_size=10,
)

# LINE_MAX is the length of a window, so that a full window is not cut again.
LINE_GAP, LINE_MAX = 0.6, 15.0
WINDOW = 15

# Windows that Small decodes at once with Thai: about 1 GB on a graphics card.
BATCH = 4

# PONYTAIL: the part is cut out of the audio, not given as clip_timestamps, because
# faster-whisper ignores vad_filter when clip_timestamps is set, and VAD is what keeps silence
# from becoming made-up text.
CLIP_PAD = 1.0


def _starts_word(words, j):
    """Thai "words" are token pieces: a piece starts a word after a space, or where Latin follows
    non-Latin."""
    text, prev = words[j]["text"], words[j - 1]["text"]

    def latin(ch):
        return ch.isascii() and ch.isalpha()

    return text[:1].isspace() or (latin(text[:1]) and not latin(prev[-1:]))


_THAI_FOLLOWING = re.compile(
    r"[\u0e30-\u0e3a\u0e45\u0e47-\u0e4e]"
)  # vowels and marks written after a consonant
_THAI_OPEN = re.compile(
    r"(?:[\u0e40-\u0e44]|\u0e31[\u0e48-\u0e4b]?)$"
)  # ends in a vowel that needs a consonant after it


def _splits_syllable(words, c):
    return bool(_THAI_FOLLOWING.match(words[c]["text"]) or _THAI_OPEN.search(words[c - 1]["text"]))


def _cut(words, lo, i, floor):
    """Index where a Line after the pause before words[i] begins: back to a word start within 3
    pieces, else back past any split Thai syllable, but not below floor. The first piece of a word
    is often timed before the pause."""
    c = next((j for j in range(i, max(lo, i - 3), -1) if _starts_word(words, j)), None)
    if c is None:
        c = i
        while c > floor and c > i - 3 and _splits_syllable(words, c):
            c -= 1
    return c


def _cap(words, lo, hi, start, end):
    if end - start <= LINE_MAX or hi - lo < 2:
        return [(lo, hi, start, end)]
    i = max(range(lo + 1, hi), key=lambda k: words[k]["start"] - words[k - 1]["end"])
    c = _cut(words, lo, i, lo + 1)
    return _cap(words, lo, c, start, words[c - 1]["end"]) + _cap(
        words, c, hi, words[i]["start"], end
    )


def _spans(words):
    """(first, past-last, start, end) per Line, splitting at pauses of LINE_GAP and capping at
    LINE_MAX."""
    spans, lo, start = [], 0, words[0]["start"]
    for i in range(1, len(words)):
        if words[i]["start"] - words[i - 1]["end"] >= LINE_GAP:
            c = _cut(words, lo, i, lo)
            if (
                c > lo
            ):  # else the whole previous stretch was a stray syllable piece: it joins this Line
                spans.append((lo, c, start, words[c - 1]["end"]))
            lo, start = c, words[i]["start"]
    spans.append((lo, len(words), start, words[-1]["end"]))
    return [part for span in spans for part in _cap(words, *span)]


# A change of speaker shorter than this between words of one speaker is noise.
FLIP_MIN = 0.4
# The model starts the first word after a pause too early, while the other person still speaks.
WORD_TAIL = 0.2


def _word_speakers(words, turns):
    out, previous = [], None
    for w in words:
        tail = max(w["start"], w["end"] - WORD_TAIL)
        previous = project.speaker_for(tail, w["end"], turns, previous)
        out.append(previous)
    lo = 0
    for i in range(1, len(out)):
        if out[i] != out[i - 1]:
            if lo and out[i] == out[lo - 1] and words[i - 1]["end"] - words[lo]["start"] < FLIP_MIN:
                out[lo:i] = [out[i]] * (i - lo)
            lo = i
    return out


def _speaker_groups(words, who):
    """(first, past-last, who) per run of one speaker, each cut snapped as at a pause so a Thai
    word stays whole."""
    cuts = [(0, who[0])]
    for i in range(1, len(words)):
        lo, label = cuts[-1]
        if who[i] == who[i - 1] or who[i] == label:
            continue
        c = _cut(words, lo, i, lo)
        if c > lo:
            cuts.append((c, who[i]))
            continue
        end = next((j for j in range(i, len(words)) if who[j] != who[i]), len(words))
        if words[end - 1]["end"] - words[i]["start"] > words[i - 1]["end"] - words[lo]["start"]:
            cuts[-1] = (lo, who[i])
    ends = [c for c, _ in cuts[1:]] + [len(words)]
    return [(lo, hi, label) for (lo, label), hi in zip(cuts, ends)]


def _line(start, end, text, conf, words, who=None):
    line = {
        "start": start,
        "end": end,
        "text": text,
        "conf": conf,
        "words": [{"text": w["text"], "prob": w["prob"]} for w in words],
    }
    if who is not None:
        line["who"] = who
    return line


def _join_fragments(lines):
    """Join Lines that were cut inside a word: a Line starting with a Thai vowel or mark that
    cannot start a word, or after one ending in a vowel that needs a consonant after it. Also join
    a run of tiny Lines (3 characters or fewer, under LINE_GAP apart) with the Line after it. Some
    models emit a segment per piece, which reads as one character per Line. A joined Line stays
    within LINE_MAX. Lines of different speakers join only across a cut inside a word, and keep
    the earlier one's speaker."""

    def tiny(ln):
        return len(re.sub(r"\s+", "", ln["text"])) <= 3

    parts = []
    for ln in lines:
        if (
            parts
            and ln["end"] - parts[0]["start"] <= LINE_MAX
            and (
                _THAI_FOLLOWING.match(ln["text"][:1])
                or _THAI_OPEN.search(parts[-1]["text"])
                or (
                    ln.get("who") == parts[0].get("who")
                    and all(tiny(p) for p in parts)
                    and ln["start"] - parts[-1]["end"] < LINE_GAP
                )
            )
        ):
            parts.append(ln)
            continue
        if parts:
            yield _merged(parts)
        parts = [ln]
    if parts:
        yield _merged(parts)


def _merged(parts):
    if len(parts) == 1:
        return parts[0]
    text = parts[0]["text"]
    for p in parts[1:]:
        text += (
            " "
            if text[-1:].isascii()
            and text[-1:].isalnum()
            and p["text"][:1].isascii()
            and p["text"][:1].isalnum()
            else ""
        ) + p["text"]
    confs = [p["conf"] for p in parts if p["conf"] is not None]
    return _line(
        parts[0]["start"],
        parts[-1]["end"],
        text,
        sum(confs) / len(confs) if confs else None,
        [w for p in parts for w in p["words"]],
        parts[0].get("who"),
    )


def lines_from_segments(segments, turns=None):
    """Yield Lines from engine segments: drop silence and empty text, split long segments at
    pauses. With turns [start, end, who], also split where the speaker changes, and each Line
    carries "who"."""
    return _join_fragments(_split_segments(segments, turns))


def _split_segments(segments, turns):
    for seg in segments:
        text, conf = seg["text"].strip(), seg.get("conf")
        if not text or ((seg.get("no_speech") or 0) > 0.8 and conf is not None and conf < -1.0):
            continue
        words = seg.get("words") or []
        groups, label = [(0, len(words), None)], None
        if turns and words:
            who = _word_speakers(words, turns)
            groups = _speaker_groups(words, who)
            label = groups[0][2]
        elif turns:
            label = project.speaker_for(seg["start"], seg["end"], turns)
        spans = [
            (lo + a, lo + b, start, end, speaker)
            for lo, hi, speaker in (groups if words else [])
            for a, b, start, end in _spans(words[lo:hi])
        ]
        if len(spans) < 2:
            # the span, because the segment can start with a piece timed before a pause
            start, end = spans[0][2:4] if spans else (seg["start"], seg["end"])
            yield _line(start, end, text, conf, words, label)
            continue
        for lo, hi, start, end, speaker in spans:
            part = "".join(w["text"] for w in words[lo:hi]).strip()
            if part:
                logs = [math.log(max(w["prob"], 1e-6)) for w in words[lo:hi]]
                yield _line(start, end, part, sum(logs) / len(logs), words[lo:hi], speaker)


def _leading_terms(vocabulary, limit):
    """The whole comma-separated terms at the start that fit in limit characters."""
    if len(vocabulary) <= limit:
        return vocabulary
    comma = vocabulary.rfind(",", 0, limit + 1)
    return vocabulary[: comma if comma > 0 else limit]


# Frames of 10 ms whose spectrum is computed at once.
FEATURE_BLOCK = 30_000


class _Features:
    """faster-whisper's feature extractor with exactly its result, and the spectrum computed a
    block at a time: for a whole 1-hour track at once, that takes over 2 GB more."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def __call__(self, waveform, padding=160, chunk_length=None):
        import numpy as np

        fe = self._inner
        if chunk_length is not None:
            fe.n_samples = chunk_length * fe.sampling_rate
            fe.nb_max_frames = fe.n_samples // fe.hop_length
        n_fft, hop = fe.n_fft, fe.hop_length
        x = np.pad(waveform.astype(np.float32, copy=False), (0, padding))
        x = np.pad(x, n_fft // 2, mode="reflect")
        frames = (len(x) - n_fft) // hop  # without the last one, as faster-whisper drops it
        window = np.hanning(n_fft + 1)[:-1].astype("float32")
        magnitudes = np.empty((n_fft // 2 + 1, frames), dtype=np.float32)
        for lo in range(0, frames, FEATURE_BLOCK):
            hi = min(lo + FEATURE_BLOCK, frames)
            part = x[lo * hop : (hi - 1) * hop + n_fft]
            stft = fe.stft(part, n_fft, hop, window=window, center=False, return_complex=True)
            magnitudes[:, lo:hi] = np.abs(stft.astype("complex64")) ** 2
        # in one go: a product of blocks can differ in the last digit, and so change a transcript
        mel = fe.mel_filters @ magnitudes
        np.log10(np.clip(mel, 1e-10, None, out=mel), out=mel)
        np.maximum(mel, mel.max() - 8.0, out=mel)
        mel += 4.0
        mel /= 4.0
        return mel


class WhisperEngine:
    def __init__(self, model_name, prefer_cpu, on_status):
        self.model_name = model_name
        self.on_status = on_status
        self.device = None
        self.language = ""
        self._model = None
        self._load(prefer_cpu)

    @staticmethod
    def available():
        # found, not imported: only the engine's process needs it, and the page asks at its start
        import importlib.util

        try:
            return importlib.util.find_spec("faster_whisper") is not None
        except ValueError:  # a module without a spec is in its place
            return False

    def _load(self, prefer_cpu):
        from faster_whisper import WhisperModel

        tries = (
            [("cuda", "float16"), ("cuda", "int8_float16")]
            if not prefer_cpu and cuda_count() > 0
            else []
        )
        last = None
        for device, ctype in tries + [("cpu", "int8")]:
            try:
                self.on_status(
                    message=(
                        "Loading the model on the "
                        f"{'graphics card' if device == 'cuda' else 'processor'}. "
                        "If it is not on this computer yet, it is downloaded first."
                    )
                )
                self._model = WhisperModel(self.model_name, device=device, compute_type=ctype)
                self._model.feature_extractor = _Features(self._model.feature_extractor)
                self.device = device
                return
            except Exception as e:
                last = e
                if tries and (device, ctype) == tries[-1]:  # the card is given up
                    self.on_status(
                        note=f"Could not use the graphics card ({str(e)[:160]}), so the processor "
                        "does the work, which is slower."
                    )
        raise last

    def use_cpu(self):
        self._model = None  # free the graphics card memory first
        self._load(True)

    @staticmethod
    def load_audio(path):
        import numpy as np

        chunks = [f.to_ndarray().reshape(-1) for f in audio_frames(path)]
        audio = np.concatenate(chunks).astype(np.float32)
        audio /= 32768.0  # in place: a long recording is hundreds of MB
        return audio

    def transcribe(self, audio_path, language, prompt, clip=None):
        """(duration in seconds of the whole audio, iterator of {start, end, text, conf, no_speech,
        words}). Sets self.language. With clip=(start, end) only that part, padded CLIP_PAD each
        side, is transcribed; times stay in the whole audio's time."""
        audio = self.load_audio(audio_path)
        total, lo = len(audio) / 16000.0, 0.0
        if clip:
            lo = max(0.0, clip[0] - CLIP_PAD)
            audio = audio[int(lo * 16000) : int(min(total, clip[1] + CLIP_PAD) * 16000)]
        # Whisper writes at most 224 tokens per window, and 30 s of Thai can need more. The Thai
        # models write no time marks, so the plain reader can end a window inside a word; the
        # batched one ends it at a pause where there is one. Small with Thai selected uses it too,
        # several windows at once, because that was much faster; it writes time marks, so its Lines
        # still break at sentences. The vocabulary goes into hotwords only: with initial_prompt
        # too, a window's prompt holds it twice.
        reader, reader_options = self._model, {}
        name = Path(self.model_name).name
        if name in models.THAI_MODELS:
            prompt = _leading_terms(prompt, models.MODEL_INFO[name]["vocabulary_max"])
            reader_options = dict(batch_size=1, chunk_length=WINDOW)
        elif (models.listed_name(self.model_name), language) == ("small", "th"):
            reader_options = dict(batch_size=BATCH, chunk_length=WINDOW, without_timestamps=False)
        if reader_options:
            from faster_whisper import BatchedInferencePipeline

            reader = BatchedInferencePipeline(self._model)
        segments, info = reader.transcribe(
            audio,
            language=language or None,
            hotwords=prompt or None,
            **reader_options,
            **DECODE,
        )
        self.language = getattr(info, "language", "")
        return total, (
            {
                "start": lo + float(s.start),
                "end": lo + float(s.end),
                "text": s.text,
                "conf": getattr(s, "avg_logprob", None),
                "no_speech": getattr(s, "no_speech_prob", 0) or 0,
                "words": [
                    {
                        "start": lo + float(w.start),
                        "end": lo + float(w.end),
                        "text": w.word,
                        "prob": float(w.probability),
                    }
                    for w in (getattr(s, "words", None) or [])
                ],
            }
            for s in segments
        )

    def voice(self, audio_path):
        """[[start, end], ...] seconds where there is voice, from the same VAD and silence length
        as decoding."""
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        stamps = get_speech_timestamps(
            self.load_audio(audio_path),
            VadOptions(min_silence_duration_ms=DECODE["vad_parameters"]["min_silence_duration_ms"]),
        )
        return [[round(t["start"] / 16000, 2), round(t["end"] / 16000, 2)] for t in stamps]


def _load_nvidia_files(data, conn):
    nvidia.use_data(data)
    error = nvidia.load()
    if error:
        note = (
            f"The NVIDIA files could not be loaded ({error[:160]}), so the processor does the "
            "work. Delete them in step 2 and download them again."
        )
        conn.send(("status", {"note": note}))
    add_nvidia_dll_dirs()


def _engine_worker(conn, inner, model_name, prefer_cpu, data):
    """Child process: own the inner engine and answer transcribe requests, streaming segments
    back."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C is the parent's to handle
    _load_nvidia_files(data, conn)
    try:
        engine = inner(model_name, prefer_cpu, lambda **kw: conn.send(("status", kw)))
    except Exception as e:
        conn.send(("failed", f"{type(e).__name__}: {e}"))
        return
    conn.send(("ready", engine.device))
    while True:
        try:
            msg = conn.recv()
        except EOFError:
            return
        try:
            if msg[0] == "voice":
                conn.send(("voice", engine.voice(msg[1])))
                continue
            dur, segments = engine.transcribe(*msg[1:])
            conn.send(("start", dur, getattr(engine, "language", "")))
            for seg in segments:
                conn.send(("seg", seg))
            conn.send(("end",))
        except BadAudio as e:
            conn.send(("bad_audio", str(e)))
        except Exception as e:
            conn.send(("error", f"{type(e).__name__}: {e}"))


def _stop_child(proc, conn):
    conn.close()
    proc.terminate()
    proc.join(5)


class EngineCrashed(RuntimeError):
    pass


class Stopped(BaseException):
    """The user stopped the run. Not an Exception, so that no handler of a failure takes it."""


class ProcessEngine:
    """The engine interface with INNER running in a child process, so a native crash there (a CUDA
    abort) becomes an error here instead of killing the server. The child, and its loaded model,
    lives as long as this, or until cancelled() is true while this waits for it: ending the process
    is the only way to stop loading a model or reading a long Recording."""

    INNER = WhisperEngine

    @classmethod
    def available(cls):
        return cls.INNER.available()

    def __init__(self, model_name, prefer_cpu, on_status, cancelled=lambda: False):
        self.model_name, self.on_status, self.language, self.device = (
            model_name,
            on_status,
            "",
            None,
        )
        self.cancelled = cancelled
        try:
            self._start(prefer_cpu)
        except EngineCrashed:
            if prefer_cpu:
                raise
            self._stop()
            on_status(
                note="The graphics card crashed while loading the model. "
                "Trying the processor, which is slower."
            )
            self._start(True)

    def _start(self, prefer_cpu):
        ctx = multiprocessing.get_context("spawn")
        self._conn, child = ctx.Pipe()
        self._proc = ctx.Process(
            target=_engine_worker,
            args=(child, self.INNER, self.model_name, prefer_cpu, nvidia.data_dir()),
            daemon=True,
        )
        self._proc.start()
        child.close()
        self._stop = weakref.finalize(self, _stop_child, self._proc, self._conn)
        kind, rest = self._recv()
        if kind == "failed":
            raise RuntimeError(rest[0])
        self.device = rest[0]

    def _recv(self):
        """Next message other than a status update, which goes straight to on_status."""
        while True:
            if self.cancelled():
                self._stop()
                raise Stopped
            try:
                if not self._conn.poll(0.1):
                    continue
                kind, *rest = self._conn.recv()
            except (EOFError, OSError):
                self._proc.join(5)
                raise EngineCrashed(
                    "the transcription process stopped unexpectedly "
                    f"(exit code {self._proc.exitcode})"
                ) from None
            if kind != "status":
                return kind, rest
            self.on_status(**rest[0])

    def use_cpu(self):
        self._stop()
        self._start(True)

    def _ask(self, *message):
        self._conn.send(message)
        kind, rest = self._recv()
        if kind == "bad_audio":
            raise BadAudio(rest[0])
        if kind == "error":
            raise RuntimeError(rest[0])
        return rest

    def transcribe(self, audio_path, language, prompt, clip=None):
        dur, self.language = self._ask("transcribe", str(audio_path), language, prompt, clip)
        return dur, self._segments()

    def _segments(self):
        while True:
            kind, rest = self._recv()
            if kind == "end":
                return
            if kind == "error":
                raise RuntimeError(rest[0])
            yield rest[0]

    def voice(self, audio_path):
        return self._ask("voice", str(audio_path))[0]


@dataclass(frozen=True)
class RunOptions:
    model: str  # what the user chose, as shown and saved
    source: str  # what the engine loads: a listed model's folder, else the name as typed
    language: "str | None"
    prefer_cpu: bool
    prompt: str
    check: bool = False  # only find where there is voice, nothing is transcribed
    stretch: "tuple | None" = (
        None  # (start, end) seconds of one Recording to transcribe again, nothing else changes
    )


class Job:
    def __init__(self, project, engine_cls=ProcessEngine):
        self.project, self.engine_cls = project, engine_cls
        nvidia.use_data(project.dir)
        self._lock = threading.Lock()
        self._st = {}
        self._engine, self._engine_key = None, None
        self._splits = False
        self._source = None  # what the latest run loads
        self._load_note = ""  # what went wrong while the engine loaded
        self._thread = None
        self._split_seconds, self._split_since = 0.0, None

    @property
    def running(self):
        return bool(self._st.get("running"))

    @property
    def _cancelled(self):
        return bool(self._st.get("cancel"))

    def status(self):
        with self._lock:
            s = dict(self._st)
            split, since = self._split_seconds, self._split_since
        if s:
            now = time.time()
            s["elapsed"] = now - self._t0
            s["listen"] = max(0.0, s["elapsed"] - split - (now - since if since else 0.0))
        return s

    def cancel(self):
        self._set(cancel=True)

    def wait(self, timeout):
        """Let a run end, up to timeout seconds."""
        if self._thread:
            self._thread.join(timeout)

    def unless_running(self, rid, change):
        """Call change, unless the Recording is in the current run; False when it is."""
        with self._lock:
            if self.running and rid in self._st["ids"]:
                return False
            change()
        return True

    def unless_using(self, folder, change):
        """Call change, unless the current run uses the model in folder; False when it does. An
        idle engine holding that model is dropped first."""

        def same(source):
            return source is not None and os.path.realpath(source) == os.path.realpath(folder)

        with self._lock:
            loaded = self._engine_key[0] if self._engine_key else None
            if self.running and (same(self._source) or same(loaded)):
                return False
            if same(loaded):  # its process ends here, before the files go
                self._engine = self._engine_key = None
            change()
        return True

    def unless_splitting(self, change):
        """Call change, unless the current run splits speakers; False when it does."""
        with self._lock:
            if self.running and self._splits:
                return False
            change()
        return True

    def unless_busy(self, change):
        """Call change, unless a run is on. An idle engine is dropped first, so that its process
        lets go of the files it loaded."""
        with self._lock:
            if self.running:
                return False
            self._engine = self._engine_key = None
            change()
        return True

    def _set(self, **kw):
        with self._lock:
            self._st.update(kw)

    def _on_status(self, message=None, note=None):
        if message is not None:
            self._set(message=message)
        if note is not None:
            self._note(note)

    def _note(self, note):
        """Add to the run's warnings, which stay on the page after it."""
        with self._lock:
            if note not in self._st["note"]:
                self._st["note"] = f"{self._st['note']} {note}".strip()

    def start(self, opts):
        with self._lock:
            if self.running:
                return {"error": "Already running"}
            if not self.engine_cls.available():
                return {"error": "faster-whisper is not installed. Run: pip install faster-whisper"}
            ids = [i for i in opts.get("recordings", []) if self.project.recording(i)]
            if not ids:
                return {"error": "Choose at least one recording"}
            stretch, error = self._stretch(opts, ids)
            if error:
                return {"error": error}
            if not opts.get("check") and not stretch:
                error = self._diarizer_error(ids)
                if error:
                    return {"error": error}
            model = opts.get("model") or "small"
            source, error = self._model_source(model)
            if error:
                return {"error": error}
            self._t0 = time.time()
            run = RunOptions(
                model,
                source,
                opts.get("language") or None,
                opts.get("device") == "cpu",
                (opts.get("prompt") or "").strip(),
                bool(opts.get("check")),
                stretch,
            )
            self._st = dict(
                running=True,
                check=run.check,
                stretch=stretch,
                cancel=False,
                phase="loading",
                message="Starting…",
                note="",
                error=None,
                recent=[],
                ids=list(ids),
                spans={},
                pos=0.0,
                dur=0.0,
                audio_done=0.0,
                index=0,
                count=len(ids),
                who="",
                model=model,
                skipped=[],
                unread=[],  # [Recording id, name, why] of each whose audio cannot be read
                failed=None,
            )
            self._split_seconds, self._split_since = 0.0, None
            self._splits = (
                not run.check
                and not stretch
                and any(self.project.recording(i)["split"] for i in ids)
            )
            self._source = source
            self._thread = threading.Thread(target=self._run, daemon=True, args=(ids, run))
            self._thread.start()
        return {"ok": True}

    def _stretch(self, opts, ids):
        """(the part to transcribe again or None, why it cannot be or None)"""
        if "start" not in opts and "end" not in opts:
            return None, None
        t = (opts.get("start"), opts.get("end"))
        if (
            len(ids) != 1
            or opts.get("check")
            or not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in t)
            or not 0 <= t[0] < t[1]
        ):
            return None, (
                "A part can only be transcribed again for one recording, with a start and an end"
            )
        return (float(t[0]), float(t[1])), None

    def _model_source(self, model):
        """(what the model loads from, why it cannot be loaded or None)"""
        if model not in models.MODEL_INFO:
            return model, None
        folder = models.load_dir(self.project.dir, model)
        if not folder:
            title = models.MODEL_INFO[model]["title"]
            return None, (
                f"{title} is not downloaded. Choose or download a speech model in step 2 first."
            )
        return str(folder), None

    def _diarizer_error(self, ids):
        """Why a chosen Recording cannot be split, or None."""
        name = next((r["name"] for r in map(self.project.recording, ids) if r and r["split"]), None)
        state = diarize.diarizer_state(self.project.dir) if name is not None else "installed"
        if state == "unsupported":
            return (
                f"{name} is set to split speakers, which is not available for this computer. "
                "Turn splitting off for it."
            )
        if state == "missing":
            return f"{name} is set to split speakers. Download speaker splitting in step 1 first."
        return None

    def _key(self, source, prefer_cpu):
        # an engine loaded before the NVIDIA files arrived runs on the processor
        return source, prefer_cpu, nvidia.installed(self.project.dir)

    def _ready_engine(self, run):
        key = self._key(run.source, run.prefer_cpu)
        # voice detection needs no particular model
        if self._engine_key != key and not (run.check and self._engine):
            self._engine = self._engine_key = None
            self._engine = self.engine_cls(
                run.source, run.prefer_cpu, self._on_status, lambda: self._cancelled
            )
            self._engine_key = key
            self._load_note = self._st["note"]
        elif not run.check:
            self._note(self._load_note)  # a later run on the same engine is as slow
        return self._engine

    def _run(self, ids, run):
        t_start = time.time()
        try:
            self._set(phase="loading", message="Getting the model ready…")
            engine = self._ready_engine(run)
            self._set(device=engine.device)
            self._t0, done = time.time(), 0.0
            for idx, rid in enumerate(ids):
                rec = self.project.recording(rid)
                if not rec or self._cancelled:
                    break
                name = rec["name"]
                self._set(
                    phase="working",
                    who=name,
                    index=idx,
                    count=len(ids),
                    pos=0.0,
                    audio_done=done,
                    dur=0.0
                    if run.check
                    else run.stretch[1] - run.stretch[0]
                    if run.stretch
                    else rec.get("duration") or 0.0,
                    message="",
                )
                try:
                    if run.check:
                        self._check(engine, rid, name)
                        continue
                    turns = None
                    if run.stretch:
                        turns = self.project.turns(rid) or None
                    elif rec["split"]:
                        turns = self._turns(rid, name)
                        if turns is None:
                            break
                        if not turns:  # keep what is there, names included
                            with self._lock:
                                self._st["skipped"] = self._st["skipped"] + [rid]
                            continue
                    done += self._transcribe_or_fall_back(engine, rid, name, run, turns)
                except BadAudio as e:  # the others can still be read
                    with self._lock:
                        self._st["unread"] = self._st["unread"] + [[rid, name, str(e)]]
            self._set(
                phase="cancelled" if self._cancelled else "done",
                message="",
                seconds=round(time.time() - t_start),
            )
        except Stopped:
            self._set(phase="cancelled", message="")
        except Exception as e:
            self._set(
                phase="error",
                error=f"{type(e).__name__}: {e}",
                trace=traceback.format_exc()[-1500:],
            )
        finally:
            if self._st["phase"] != "done":  # its process may be gone, or still at work
                # the local name too: the process then ends here, before the run shows as over
                self._engine = self._engine_key = engine = None
            self._set(running=False)

    def _transcribe_or_fall_back(self, engine, rid, name, run, turns):
        for attempt in (0, 1):
            try:
                return self._transcribe(engine, rid, name, run, turns)
            except BadAudio:
                raise  # neither the graphics card's fault nor another device's to fix
            except Exception as e:
                if isinstance(e, EngineCrashed):
                    self._engine = self._engine_key = None  # its process is gone
                if engine.device != "cuda" or attempt or self._cancelled:
                    raise
                self._note(
                    f"The graphics card failed while working ({str(e)[:160]}). "
                    "Switching to the processor, which is slower."
                )
                self._engine_key = None
                engine.use_cpu()
                self._engine, self._engine_key = engine, self._key(run.source, True)
                self._set(device=engine.device)

    def _audio(self, rid, name):
        a = self.project.audio(rid)
        if not a:
            raise BadAudio(f"The audio file for {name} is missing.")
        return a[0]

    def _turns(self, rid, name):
        """Who speaks when in a Recording; None when cancelled."""
        self._set(message=f"Finding who speaks in {name}…")
        with self._lock:
            self._split_since = time.time()
        try:
            path = self._audio(rid, name)
            return diarize.turns(path, self.project.dir, lambda: self._cancelled)
        except BadAudio:
            raise
        except Exception:
            self._set(failed="split")
            raise
        finally:
            with self._lock:
                self._split_seconds += time.time() - self._split_since
                self._split_since = None

    def _check(self, engine, rid, name):
        speech = self._voice(engine, name, self._audio(rid, name))
        if speech is not None:
            self.project.set_speech(rid, speech)

    def _transcribe(self, engine, rid, name, run, turns):
        """One Recording: collect its Lines locally, and only a finished run replaces the old ones.
        Returns the audio length, so the estimate can count what earlier ones took."""
        path = self._audio(rid, name)
        self._set(message=f"Reading {name}'s audio…")
        dur, segments = engine.transcribe(path, run.language, run.prompt, run.stretch)
        return self._collect(engine, rid, name, run, dur, segments, path, turns)

    def _collect(self, engine, rid, name, run, dur, segments, path, turns):
        t0, dur = (run.stretch[0], run.stretch[1] - run.stretch[0]) if run.stretch else (0.0, dur)
        self._set(dur=dur, message="")
        with self._lock:
            self._st["spans"][rid] = []
        detected = "" if run.language else getattr(engine, "language", "")
        if not run.language:
            self._set(detected=detected)
        kept = []
        for line in lines_from_segments(segments, turns):
            if self._cancelled:
                return dur  # keep the previous Lines
            self._set(pos=min(max(float(line["end"]) - t0, 0.0), dur))
            kept.append(line)
            with self._lock:
                self._st["spans"][rid].append([line["start"], line["end"]])
                self._st["recent"] = (
                    self._st["recent"] + [f"{name} [{project.hms(line['start'])}] {line['text']}"]
                )[-4:]
        if run.stretch and not self._cancelled:
            self.project.replace_stretch(rid, *run.stretch, kept)
            return dur
        speech = self._voice(engine, name, path) if not self._cancelled else None
        if not self._cancelled:
            record = {
                "model": run.model,
                "language": run.language or "auto",
                "vocabulary": run.prompt,
                "device": engine.device,
                "at": time.time(),
            }
            if not run.language:
                record["detected"] = detected
            self.project.replace_lines(rid, kept, dur, record, speech, turns)
        return dur

    def _voice(self, engine, name, path):
        """Where there is voice; None when it could not be found, which must not lose a finished
        transcription."""
        self._set(message=f"Checking {name} for missed speech…")
        try:
            return engine.voice(path)
        except (EngineCrashed, BadAudio):
            raise
        except Exception as e:
            self._note(
                f"Could not check {name} for missed speech ({str(e)[:160]}), "
                "so none is shown for it."
            )
