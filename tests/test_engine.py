import multiprocessing
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from helpers import IsolatedEngine

from transcribey import models, transcribe
from transcribey.models import MODEL_FILES, MODEL_INFO, THAI_MODELS, model_catalog
from transcribey.transcribe import (
    CLIP_PAD,
    DECODE,
    EngineCrashed,
    Stopped,
    WhisperEngine,
    _Features,
)


class ModelCatalogTest(unittest.TestCase):
    def setUp(self):
        self.cache = mock.patch.object(models, "cached_dir", return_value=None)
        self.cache.start()
        self.addCleanup(mock.patch.stopall)

    def test_lists_every_model_with_its_state(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "models" / "pathumma").mkdir(parents=True)
            (Path(d) / "models" / "pathumma" / "model.bin").write_bytes(b"")
            (Path(d) / "models" / "typhoon").mkdir(parents=True)
            for f in MODEL_FILES:
                (Path(d) / "models" / "typhoon" / f).write_bytes(b"")
            catalog = {m["name"]: m for m in model_catalog(d)}
        self.assertEqual(
            list(catalog),
            ["openthai", "typhoon", "pathumma", "large-v3", "large-v3-turbo", "medium", "small"],
        )
        self.assertEqual(
            {n: (m["thai"], m["state"], m["removable"]) for n, m in catalog.items() if m["thai"]},
            {
                "openthai": (True, "missing", False),
                "typhoon": (True, "installed", True),
                "pathumma": (True, "incomplete", True),
            },
        )
        self.assertEqual({n for n, m in catalog.items() if "terms" in m}, {"openthai", "typhoon"})
        self.assertEqual(
            {n: m["vocabulary_max"] for n, m in catalog.items() if "vocabulary_max" in m},
            {"openthai": 100, "typhoon": 0, "pathumma": 100},
        )
        self.assertEqual(
            {n for n, m in catalog.items() if m["slow"]},
            {"medium", "large-v3-turbo", "large-v3", "openthai", "typhoon", "pathumma"},
        )
        self.assertEqual(
            {m["default"]: n for n, m in catalog.items() if m.get("default")},
            {"cpu": "small", "gpu": "large-v3"},
        )
        self.assertTrue(
            all(m["title"] and m["note"] and m["quality"] and m["size"] for m in catalog.values())
        )

    def test_missing_thai_model(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(
                {m["name"]: m["state"] for m in model_catalog(d) if m["thai"]},
                {"openthai": "missing", "typhoon": "missing", "pathumma": "missing"},
            )

    def test_a_thai_folder_without_a_license_is_installed(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / "models" / "openthai"
            folder.mkdir(parents=True)
            for f in MODEL_FILES:
                (folder / f).write_bytes(b"")
            self.assertEqual(models.model_state(d, "openthai"), "installed")

    def test_the_cached_folder_needs_every_file(self):
        source = {"repo": "someone/model", "files": {"model.bin": (), "config.json": ()}}
        self.cache.stop()
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "models--someone--model"
            snapshot = repo / "snapshots" / "abc"
            snapshot.mkdir(parents=True)
            (repo / "refs").mkdir()
            (repo / "refs" / "main").write_text("abc")
            (snapshot / "model.bin").write_bytes(b"")
            with mock.patch("huggingface_hub.constants.HF_HUB_CACHE", tmp):
                self.assertIsNone(models.cached_dir(source))
                (snapshot / "config.json").write_bytes(b"")
                self.assertEqual(models.cached_dir(source), snapshot)

    def test_openthai_repo(self):
        self.assertEqual(THAI_MODELS["openthai"], "iapp/OpenThai2.1-ASR-Offline-20261212")


class WhisperEngineTest(unittest.TestCase):
    def test_segments_carry_word_timings(self):
        word = type("W", (), {"start": 0.0, "end": 0.5, "word": " hi", "probability": 0.9})
        segment = type(
            "S",
            (),
            {
                "start": 0.0,
                "end": 1.0,
                "text": " hi",
                "avg_logprob": -0.2,
                "no_speech_prob": 0.1,
                "words": [word],
            },
        )

        class Model:
            def transcribe(self, audio, **kw):
                return iter([segment]), type("Info", (), {"language": "th"})

        class Engine(WhisperEngine):
            load_audio = staticmethod(lambda path: [0.0] * 32000)

            def _load(self, prefer_cpu):
                self._model, self.device = Model(), "cpu"

        engine = Engine("m", True, lambda **kw: None)
        dur, segs = engine.transcribe("a.wav", "th", "")
        self.assertEqual((dur, engine.language), (2.0, "th"))
        self.assertEqual(
            list(segs)[0]["words"], [{"start": 0.0, "end": 0.5, "text": " hi", "prob": 0.9}]
        )

    def test_clip_cuts_the_padded_part_and_keeps_times_in_the_whole_audio(self):
        word = type("W", (), {"start": 0.5, "end": 1.0, "word": " hi", "probability": 0.9})
        segment = type(
            "S",
            (),
            {
                "start": 0.5,
                "end": 1.0,
                "text": " hi",
                "avg_logprob": -0.2,
                "no_speech_prob": 0.1,
                "words": [word],
            },
        )
        got = []

        class Model:
            def transcribe(self, audio, **kw):
                got.append((len(audio), kw))
                return iter([segment]), type("Info", (), {"language": "th"})

        class Engine(WhisperEngine):
            load_audio = staticmethod(lambda path: [0.0] * 16000 * 100)

            def _load(self, prefer_cpu):
                self._model, self.device = Model(), "cpu"

        engine = Engine("m", True, lambda **kw: None)
        for clip, secs, first in (
            ((10, 20), 12, 9.0),
            ((0.5, 5), 6.0, 0.0),
            ((97, 99.5), 4.0, 96.0),
        ):
            dur, segs = engine.transcribe("a.wav", "th", "", clip)
            seg0 = list(segs)[0]
            self.assertEqual(
                (dur, got[-1][0] / 16000, seg0["start"], seg0["words"][0]["end"]),
                (100.0, secs, first + 0.5, first + 1.0),
            )
        self.assertNotIn("clip_timestamps", got[-1][1])
        self.assertEqual(CLIP_PAD, 1.0)

    def test_only_thai_models_read_windows_that_end_at_pauses(self):
        word = type("W", (), {"start": 0.5, "end": 1.0, "word": " hi", "probability": 0.9})
        segment = type("S", (), {"start": 0.5, "end": 1.0, "text": " hi", "words": [word]})
        plain, batched = [], []

        class Model:
            def transcribe(self, audio, **kw):
                plain.append(kw)
                return iter([segment]), type("Info", (), {"language": "th"})

        class Pipeline:
            def __init__(self, model):
                self.model = model

            def transcribe(self, audio, **kw):
                batched.append((self.model, kw))
                return iter([segment]), type("Info", (), {"language": "th"})

        class Engine(WhisperEngine):
            load_audio = staticmethod(lambda path: [0.0] * 16000 * 100)

            def _load(self, prefer_cpu):
                self._model, self.device = Model(), "cpu"

        library = types.ModuleType("faster_whisper")
        library.BatchedInferencePipeline = Pipeline
        with mock.patch.dict(sys.modules, {"faster_whisper": library}):
            thai = Engine("/data/models/openthai", True, lambda **kw: None)
            segs = list(thai.transcribe("a.wav", "th", "names", (10, 20))[1])
            general = Engine("m", True, lambda **kw: None)
            general.transcribe("a.wav", "th", "names")

            limit = MODEL_INFO["openthai"]["vocabulary_max"]
            terms = [f"term-{i:04}" for i in range(30)]
            # n terms of 9 characters and their separators take 11n - 2 characters
            long, fits = ", ".join(terms), ", ".join(terms[: (limit + 2) // 11])
            exact = "a" * (limit - 6) + ", bbbb"
            for prompt in (long, fits, exact, exact + ", cccc", "x" * (limit + 50)):
                thai.transcribe("a.wav", "th", prompt)
            general.transcribe("a.wav", "th", long)
            Engine("/data/models/typhoon", True, lambda **kw: None).transcribe(
                "a.wav", "th", "term-a"
            )

        self.assertEqual((len(batched), len(plain)), (7, 2))
        self.assertEqual(
            [got["hotwords"] for _, got in batched[1:]],
            [fits, fits, exact, exact, "x" * limit, None],
        )
        self.assertEqual(plain[1]["hotwords"], long)
        model, kw = batched[0]
        self.assertIs(model, thai._model)
        self.assertEqual(
            {k: kw[k] for k in ("batch_size", "chunk_length")},
            {"batch_size": 1, "chunk_length": 15},
        )
        for got in (kw, plain[0]):
            self.assertEqual({k: got[k] for k in DECODE}, DECODE)
            self.assertEqual((got["language"], got["hotwords"]), ("th", "names"))
            self.assertNotIn("initial_prompt", got)
        self.assertNotIn("chunk_length", plain[0])
        self.assertNotIn("batch_size", plain[0])
        self.assertEqual((segs[0]["start"], segs[0]["words"][0]["end"]), (9.5, 10.0))

    def _batched_engine(self, model, device, calls):
        """An engine on model that records how it reads."""

        def segment(start):
            return type("S", (), {"start": start, "end": start + 1, "text": f"w{start}"})

        class Model:
            def transcribe(self, audio, **kw):
                calls.append(("plain", kw))
                return iter([segment(0.0)]), type("Info", (), {"language": "th"})

        class Pipeline:
            def __init__(self, model):
                pass

            def transcribe(self, audio, **kw):
                calls.append(("batched", kw))
                return iter([segment(0.0)]), type("Info", (), {"language": "th"})

        class Engine(WhisperEngine):
            load_audio = staticmethod(lambda path: [0.0] * 16000 * 100)

            def _load(self, prefer_cpu):
                self._model, self.device = Model(), device

        library = types.ModuleType("faster_whisper")
        library.BatchedInferencePipeline = Pipeline
        patch = mock.patch.dict(sys.modules, {"faster_whisper": library})
        patch.start()
        self.addCleanup(patch.stop)
        return Engine(model, device == "cpu", lambda **kw: None)

    def test_only_small_with_thai_reads_several_windows_at_once(self):
        cached = MODEL_INFO["small"]["source"]["revision"]
        for model, language, batched in (
            ("/data/models/small", "th", True),
            (f"/cache/snapshots/{cached}", "th", True),
            ("small", "th", True),
            ("/data/models/small", "en", False),
            ("/data/models/small", "", False),
            ("large-v3", "th", False),
            ("someone/custom-model", "th", False),
            ("someone/small", "th", False),
        ):
            for device in ("cpu", "cuda"):
                with self.subTest(model=model, language=language, device=device):
                    calls = []
                    engine = self._batched_engine(model, device, calls)
                    list(engine.transcribe("a.wav", language, "names")[1])
                    reader, got = calls[0]
                    self.assertEqual(reader, "batched" if batched else "plain")
                    self.assertEqual({k: got[k] for k in DECODE}, DECODE)
                    self.assertEqual(got["hotwords"], "names")
                    expected = (4, 15, False) if batched else (None, None, None)
                    keys = ("batch_size", "chunk_length", "without_timestamps")
                    self.assertEqual(tuple(got.get(k) for k in keys), expected)

    def test_voice_lists_seconds_with_voice(self):
        vad = types.ModuleType("faster_whisper.vad")
        vad.VadOptions = lambda **kw: kw
        vad.get_speech_timestamps = lambda audio, opts: (
            [{"start": 16000, "end": 40000}] if opts == {"min_silence_duration_ms": 500} else []
        )

        class Engine(WhisperEngine):
            load_audio = staticmethod(lambda path: [0.0] * 48000)

            def _load(self, prefer_cpu):
                pass

        with mock.patch.dict(
            sys.modules,
            {"faster_whisper": types.ModuleType("faster_whisper"), "faster_whisper.vad": vad},
        ):
            self.assertEqual(Engine("m", True, lambda **kw: None).voice("a.wav"), [[1.0, 2.5]])


class LoadTest(unittest.TestCase):
    def test_the_warning_comes_only_when_the_card_is_given_up(self):
        for works, device, warned in (("int8_float16", "cuda", 0), ("int8", "cpu", 1)):

            class Model:
                feature_extractor = None

                def __init__(self, name, device, compute_type, works=works):
                    if compute_type != works:
                        raise RuntimeError(f"no {compute_type}")

            library = types.ModuleType("faster_whisper")
            library.WhisperModel = Model
            said = []
            with (
                mock.patch.dict(sys.modules, {"faster_whisper": library}),
                mock.patch.object(transcribe, "cuda_count", lambda: 1),
            ):
                engine = WhisperEngine("m", False, lambda said=said, **kw: said.append(kw))
            notes = [kw["note"] for kw in said if "note" in kw]
            self.assertEqual((engine.device, len(notes)), (device, warned))


class FeaturesTest(unittest.TestCase):
    def test_a_block_at_a_time_gives_exactly_what_faster_whisper_gives(self):
        import numpy as np
        from faster_whisper.feature_extractor import FeatureExtractor

        noise = np.random.default_rng(0).normal(0, 0.1, 16000 * 20).astype("float32")
        noise[16000 * 5 : 16000 * 12] *= 1e-4  # a quiet stretch, which the floor clips
        for bands in (80, 128):  # Large v3 and Turbo use 128
            for block in (700, transcribe.FEATURE_BLOCK):
                with mock.patch.object(transcribe, "FEATURE_BLOCK", block):
                    lean = _Features(FeatureExtractor(feature_size=bands))
                    whole = FeatureExtractor(feature_size=bands)
                    for samples, options in (
                        (noise, {}),
                        (noise[:1000], {}),
                        (noise[:0], {}),
                        (noise[:112000], {"chunk_length": 7}),
                        (noise, {"padding": False}),
                    ):
                        got, want = lean(samples, **options), whole(samples, **options)
                        self.assertEqual((got.shape, got.dtype), (want.shape, want.dtype))
                        np.testing.assert_array_equal(got, want)
                        self.assertEqual(lean.nb_max_frames, whole.nb_max_frames)


class ProcessEngineTest(unittest.TestCase):
    def test_runs_in_a_child_process_and_streams_segments(self):
        notes = []
        engine = IsolatedEngine("ok", False, lambda **kw: notes.append(kw))
        dur, segs = engine.transcribe("a.wav", None, "")
        texts = [s["text"] for s in segs]
        self.assertEqual((dur, engine.device, engine.language, len(texts)), (4.0, "cuda", "th", 2))
        self.assertNotEqual(texts[0].split()[1], str(os.getpid()))
        self.assertIn({"message": "loaded on cuda"}, notes)

    def test_clip_goes_over_the_pipe(self):
        engine = IsolatedEngine("clip", True, lambda **kw: None)
        self.assertEqual(
            [s["text"] for s in engine.transcribe("a.wav", "th", "", (3.0, 4.5))[1]],
            ["clip (3.0, 4.5)"],
        )
        self.assertEqual(
            [s["text"] for s in engine.transcribe("a.wav", "th", "")[1]], ["clip None"]
        )

    def test_voice_goes_over_the_pipe_and_errors_and_crashes_come_back(self):
        engine = IsolatedEngine("ok", True, lambda **kw: None)
        self.assertEqual(engine.voice("a.wav"), [[0.0, 1.5]])
        self.assertEqual(
            next(engine.transcribe("a.wav", "th", "")[1])["text"].split()[2:], ["line", "0"]
        )
        with self.assertRaisesRegex(RuntimeError, "no vad"):
            IsolatedEngine("bad-voice", True, lambda **kw: None).voice("a.wav")
        with self.assertRaises(EngineCrashed):
            IsolatedEngine("crash-in-voice", True, lambda **kw: None).voice("a.wav")

    def test_crash_while_loading_on_the_gpu_retries_on_the_processor(self):
        notes = []
        engine = IsolatedEngine("crash-on-load", False, lambda **kw: notes.append(kw))
        self.assertEqual(engine.device, "cpu")
        self.assertTrue(any("graphics card" in n.get("note", "") for n in notes))

    def test_cancel_ends_the_child_whatever_it_is_doing(self):
        for model, work in (
            ("hang-load", None),
            ("hang-read", lambda engine: engine.transcribe("a.wav", "th", "")),
            ("hang-voice", lambda engine: engine.voice("a.wav")),
            ("slow", lambda engine: list(engine.transcribe("a.wav", "th", "")[1])),
        ):
            with self.subTest(model=model):
                stop = threading.Event()
                timer = threading.Timer(1.5, stop.set)
                t = time.time()
                timer.start()
                with self.assertRaises(Stopped):
                    engine = IsolatedEngine(model, True, lambda **kw: None, stop.is_set)
                    for _ in range(5):  # the slow one needs more than one run
                        work(engine)
                self.assertLess(time.time() - t, 5.0)
                self.assertEqual(multiprocessing.active_children(), [])


class StartTest(unittest.TestCase):
    def test_answering_the_page_loads_none_of_the_engine(self):
        code = """
import sys, tempfile, threading, urllib.request
from transcribey import server, transcribe
from transcribey.project import Project

with tempfile.TemporaryDirectory() as data:
    project = Project(data)
    httpd = server.make_server("127.0.0.1", 0, project, transcribe.Job(project))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/api/state"
    urllib.request.urlopen(url, timeout=30).read()
    httpd.shutdown()
heavy = (
    "faster_whisper",
    "ctranslate2",
    "av",
    "numpy",
    "onnxruntime",
    "huggingface_hub.file_download",
)
print([name for name in heavy if name in sys.modules])
"""
        src = Path(models.__file__).resolve().parents[1]
        env = {**os.environ, "CUDA_VISIBLE_DEVICES": "-1", "PYTHONPATH": str(src)}
        with tempfile.TemporaryDirectory() as cache:
            env["HF_HUB_CACHE"] = cache
            done = subprocess.run(
                [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
            )
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "[]"), done.stderr)


if __name__ == "__main__":
    unittest.main()
