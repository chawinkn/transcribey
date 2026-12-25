import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import FakeEngine, IsolatedEngine, compressed, pw, seg, texts, upload, w, wav

from transcribey import audio, convert_model, diarize
from transcribey.models import MODEL_FILES
from transcribey.project import Project
from transcribey.transcribe import (
    CLIP_PAD,
    Job,
)


class JobTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p = Project(Path(self.tmp.name))
        upload(self.p, "1-a.wav", wav())
        self.sid = self.p.state()["recordings"][0]["id"]
        self.p.replace_lines(self.sid, [seg(0, "old")])

    def run_job(self, engine_cls, **opts):
        job = Job(self.p, engine_cls)
        FakeEngine.job = job
        self.assertEqual(job.start({"recordings": [self.sid], "model": "m", **opts}), {"ok": True})
        job._thread.join(10)
        return job

    def test_success_replaces_lines_and_filters(self):
        job = self.run_job(FakeEngine)
        st = job.status()
        self.assertEqual((st["phase"], st["running"], st["device"]), ("done", False, "cpu"))
        self.assertEqual(st["recent"], ["a [00:00] hello", "a [00:03] world"])
        self.assertNotIn("t0", st)
        self.assertEqual([t for _, t in texts(self.p)], ["hello", "world"])
        self.assertEqual(self.p.recording(self.sid)["duration"], 4.0)

    def test_status_lists_the_people_and_each_line_span(self):
        st = self.run_job(FakeEngine).status()
        self.assertEqual(st["ids"], [self.sid])
        self.assertEqual([a for a, _ in st["spans"][self.sid]], [0.0, 3.0])

    def test_success_stores_the_voice_stretches(self):
        self.run_job(FakeEngine)
        self.assertEqual(Project(self.p.dir).recording(self.sid)["speech"], [[0.0, 3.5]])
        self.assertEqual(self.p.state()["recordings"][0]["missed"], [{"start": 1.0, "end": 3.0}])

    def test_failed_or_cancelled_run_keeps_previous_voice(self):
        self.run_job(FakeEngine)

        class Boom(FakeEngine):
            speech = [[9.0, 10.0]]

            def transcribe(self, path, language, prompt, clip=None):
                raise RuntimeError("boom")

        class Cancelling(Boom):
            def transcribe(self, path, language, prompt, clip=None):
                FakeEngine.job.cancel()
                return FakeEngine.transcribe(self, path, language, prompt, clip)

        for engine_cls in (Boom, Cancelling):
            self.run_job(engine_cls)
            self.assertEqual(self.p.recording(self.sid)["speech"], [[0.0, 3.5]])
            self.assertEqual([t for _, t in texts(self.p)], ["hello", "world"])

    def test_voice_failure_still_saves_the_lines(self):
        class NoVad(FakeEngine):
            def voice(self, path):
                raise RuntimeError("vad broke")

        st = self.run_job(NoVad).status()
        self.assertEqual(st["phase"], "done")
        self.assertIn("Could not check a for missed speech (vad broke)", st["note"])
        self.assertEqual([t for _, t in texts(self.p)], ["hello", "world"])
        self.assertNotIn("speech", self.p.recording(self.sid))

    def test_voice_goes_through_the_child_process(self):
        self.run_job(IsolatedEngine, device="cpu")
        self.assertEqual(self.p.recording(self.sid)["speech"], [[0.0, 1.5]])

    def test_crash_while_finding_voice_ends_the_run_and_keeps_old_lines(self):
        st = self.run_job(IsolatedEngine, model="crash-in-voice", device="cpu").status()
        self.assertEqual(st["phase"], "error")
        self.assertIn("stopped unexpectedly", st["error"])
        self.assertEqual([t for _, t in texts(self.p)], ["old"])

    def stretch_setup(self):
        self.p.replace_lines(
            self.sid,
            [seg(0, "a"), seg(5, "b"), seg(10, "c"), seg(20, "d")],
            30.0,
            {"model": "old"},
            [[0.0, 25.0]],
        )
        by = {ln["text"]: ln["id"] for ln in self.p.state()["lines"]}
        self.p.edit_lines([{"id": by["c"], "text": "c fixed"}, {"id": by["b"], "ok": True}])
        self.before = self.p.state()
        return by

    def stretch_job(self, engine_cls, start=9, end=12, **opts):
        job = Job(self.p, engine_cls)
        FakeEngine.job = job
        self.assertEqual(
            job.start({"recordings": [self.sid], "start": start, "end": end, "model": "m", **opts}),
            {"ok": True},
        )
        job._thread.join(10)
        return job

    def test_stretch_run_asks_for_the_stretch_only_and_changes_only_lines_inside(self):
        self.stretch_setup()
        asked = []

        class Clipped(FakeEngine):
            segments = [
                seg(8.0, "outside here"),
                seg(9.5, "new one"),
                seg(10.5, "new two"),
                seg(12.0, "after here"),
            ]
            speech = [[99.0, 100.0]]

            def transcribe(self, path, language, prompt, clip=None):
                asked.append(clip)
                lo, hi = clip[0] - CLIP_PAD, clip[1] + CLIP_PAD
                return 30.0, iter([s for s in self.segments if s["start"] >= lo and s["end"] <= hi])

            def voice(self, path):
                raise AssertionError("a stretch run must not look for voice")

        job = self.stretch_job(Clipped, language="th", prompt="สมชาย")
        st = job.status()
        self.assertEqual(
            (st["phase"], asked, st["dur"], st["pos"]), ("done", [(9.0, 12.0)], 3.0, 3.0)
        )
        after = Project(self.p.dir).state()
        self.assertEqual(
            [ln["text"] for ln in after["lines"]], ["a", "b", "new one", "new two", "d"]
        )

        def keep(s):
            return [ln for ln in s["lines"] if ln["text"] in ("a", "b", "d")]

        self.assertEqual(keep(after), keep(self.before))
        self.assertTrue(
            all(
                not ln["ok"] and not ln["edited"]
                for ln in after["lines"]
                if ln["text"] in ("new one", "new two")
            )
        )
        sp = self.p.recording(self.sid)
        self.assertEqual(
            (sp["run"], sp["speech"], sp["duration"]), ({"model": "old"}, [[0.0, 25.0]], 30.0)
        )

    def test_failed_cancelled_or_crashed_stretch_run_changes_nothing(self):
        self.stretch_setup()

        def saved():
            return (Project(self.p.dir).state(), self.p.recording(self.sid))

        class Boom(FakeEngine):
            def transcribe(self, path, language, prompt, clip=None):
                def gen():
                    yield seg(10, "partial")
                    raise RuntimeError("boom")

                return 30.0, gen()

        class Cancelling(FakeEngine):
            def transcribe(self, path, language, prompt, clip=None):
                def gen():
                    yield seg(10, "first")
                    FakeEngine.job.cancel()
                    yield seg(11, "second")

                return 30.0, gen()

        want = saved()
        for engine_cls, phase in ((Boom, "error"), (Cancelling, "cancelled")):
            self.assertEqual(self.stretch_job(engine_cls).status()["phase"], phase)
            self.assertEqual(saved(), want)
        st = self.stretch_job(IsolatedEngine, model="crash-always", device="cpu").status()
        self.assertEqual(st["phase"], "error")
        self.assertIn("stopped unexpectedly", st["error"])
        self.assertEqual(saved(), want)

    def test_stretch_run_goes_through_the_child_process(self):
        self.stretch_setup()
        self.assertEqual(
            self.stretch_job(IsolatedEngine, model="clip", device="cpu").status()["phase"], "done"
        )
        self.assertEqual(
            [ln["text"] for ln in self.p.state()["lines"]], ["a", "b", "clip (9.0, 12.0)", "d"]
        )

    def test_stretch_needs_exactly_one_person_and_a_real_range(self):
        upload(self.p, "2-b.wav", wav())
        ids = [s["id"] for s in self.p.state()["recordings"]]
        job = Job(self.p, FakeEngine)
        for opts in (
            {"recordings": ids, "start": 1, "end": 2},
            {"recordings": ["nope"], "start": 1, "end": 2},
            {"recordings": [], "start": 1, "end": 2},
            {"recordings": ids[:1], "start": 1},
            {"recordings": ids[:1], "start": 3, "end": 2},
            {"recordings": ids[:1], "start": -1, "end": 2},
            {"recordings": ids[:1], "start": "1", "end": 2},
            {"recordings": ids[:1], "start": 1, "end": 2, "check": True},
        ):
            self.assertIn("error", job.start(opts), opts)
        self.assertEqual(job.status(), {})

    def check_job(self, engine_cls, ids=None, **opts):
        job = Job(self.p, engine_cls)
        FakeEngine.job = job
        self.assertEqual(
            job.start({"recordings": ids or [self.sid], "check": True, "model": "m", **opts}),
            {"ok": True},
        )
        job._thread.join(10)
        return job

    def test_check_saves_the_voice_and_leaves_lines_ticks_and_edits_alone(self):
        self.p.replace_lines(
            self.sid, [seg(0, "old"), seg(5, "later")], run={"model": "m", "at": 1.0}
        )
        first = self.p.state()["lines"][0]["id"]
        self.p.edit_lines([{"id": first, "text": "fixed", "ok": True}])
        before = self.p.state()

        class NoTranscribing(FakeEngine):
            def transcribe(self, path, language, prompt, clip=None):
                raise AssertionError("a check must not transcribe")

        st = self.check_job(NoTranscribing).status()
        after = Project(self.p.dir).state()
        self.assertEqual((st["phase"], st["check"]), ("done", True))
        self.assertEqual(after["lines"], before["lines"])

        def strip(state):
            return [
                {k: v for k, v in s.items() if k not in ("speech", "missed")}
                for s in state["recordings"]
            ]

        self.assertEqual(strip(after), strip(before))
        self.assertEqual(after["recordings"][0]["speech"], [[0.0, 3.5]])
        self.assertEqual(after["recordings"][0]["missed"], [{"start": 1.0, "end": 3.5}])

    def test_check_failure_changes_nothing_for_that_person_and_is_reported(self):
        upload(self.p, "2-b.wav", wav())
        ids = [s["id"] for s in self.p.state()["recordings"]]
        before = self.p.state()

        class OneNoVad(FakeEngine):
            def voice(self, path):
                if path.stem == ids[0]:
                    raise RuntimeError("vad broke")
                return super().voice(path)

        st = self.check_job(OneNoVad, ids).status()
        self.assertEqual(st["phase"], "done")
        self.assertIn("vad broke", st["note"])
        speakers = self.p.state()["recordings"]
        self.assertNotIn("speech", speakers[0])
        self.assertEqual(speakers[1]["speech"], [[0.0, 3.5]])
        self.assertEqual(self.p.state()["lines"], before["lines"])

    def test_check_cancel_stops_between_people(self):
        upload(self.p, "2-b.wav", wav())
        ids = [s["id"] for s in self.p.state()["recordings"]]

        class Cancelling(FakeEngine):
            def voice(self, path):
                FakeEngine.job.cancel()
                return super().voice(path)

        st = self.check_job(Cancelling, ids).status()
        self.assertEqual(st["phase"], "cancelled")
        speakers = self.p.state()["recordings"]
        self.assertEqual(["speech" in s for s in speakers], [True, False])

    def test_check_reuses_a_loaded_engine_whatever_model_is_chosen(self):
        loaded = []

        class Counting(FakeEngine):
            def __init__(self, model_name, *a):
                loaded.append(model_name)
                super().__init__(model_name, *a)

        job = Job(self.p, Counting)
        for opts in ({"model": "m"}, {"model": "other", "check": True}, {"model": "m"}):
            self.assertEqual(job.start({"recordings": [self.sid], **opts}), {"ok": True})
            job._thread.join(10)
        self.assertEqual(loaded, ["m"])

    def test_check_crash_ends_the_run_and_the_next_one_gets_a_fresh_engine(self):
        job = Job(self.p, IsolatedEngine)
        for model, want in (("crash-in-voice", "error"), ("m", "done")):
            self.assertEqual(
                job.start(
                    {"recordings": [self.sid], "check": True, "model": model, "device": "cpu"}
                ),
                {"ok": True},
            )
            job._thread.join(10)
            self.assertEqual(job.status()["phase"], want, job.status().get("error"))
            if want == "error":
                self.assertIn("stopped unexpectedly", job.status()["error"])
                self.assertNotIn("speech", self.p.recording(self.sid))
        self.assertEqual(self.p.recording(self.sid)["speech"], [[0.0, 1.5]])
        self.assertEqual([t for _, t in texts(self.p)], ["old"])

    def test_words_reach_the_state(self):
        class Worded(FakeEngine):
            segments = [{**seg(0, "hello"), "words": [w("hello", 0.0, 0.5, 0.2)]}]

        self.run_job(Worded)
        self.assertEqual(self.p.state()["lines"][0]["words"], [pw("hello", 0.2)])

    def test_success_records_the_run_options(self):
        self.run_job(FakeEngine, language="th", prompt=" สมชาย, Kubernetes ")
        run = Project(self.p.dir).recording(self.sid)["run"]
        self.assertEqual(
            {k: run[k] for k in ("model", "language", "vocabulary", "device")},
            {"model": "m", "language": "th", "vocabulary": "สมชาย, Kubernetes", "device": "cpu"},
        )
        self.assertGreater(run["at"], 0)

    def test_status_reports_audio_already_done_by_earlier_speakers(self):
        upload(self.p, "2-b.wav", wav())
        ids = [s["id"] for s in self.p.state()["recordings"]]
        seen = []

        class Watching(FakeEngine):
            def transcribe(self, path, language, prompt, clip=None):
                seen.append(FakeEngine.job.status()["audio_done"])
                return super().transcribe(path, language, prompt, clip)

        job = Job(self.p, Watching)
        FakeEngine.job = job
        self.assertEqual(job.start({"recordings": ids, "model": "m"}), {"ok": True})
        job._thread.join(10)
        self.assertEqual(seen, [0.0, 4.0])

    def test_vocabulary_reaches_engine(self):
        got = []

        class Listening(FakeEngine):
            def transcribe(self, path, language, prompt, clip=None):
                got.append((language, prompt))
                return super().transcribe(path, language, prompt, clip)

        self.run_job(Listening, language="th", prompt="  สมชาย, Kubernetes ")
        self.assertEqual(got, [("th", "สมชาย, Kubernetes")])

    def test_hallucinated_lines_are_kept_and_flagged(self):
        class Noisy(FakeEngine):
            segments = [seg(0, "สวัสดี"), seg(1, "อีเขียบ อีเขียบ อีเขียบ อีเขียบ"), seg(2, "además habíaон")]

        self.run_job(Noisy)
        lines = Project(self.p.dir).state()["lines"]
        self.assertEqual(
            [(ln["text"], ln["reasons"]) for ln in lines],
            [
                ("สวัสดี", []),
                ("อีเขียบ อีเขียบ อีเขียบ อีเขียบ", ["repeated phrase"]),
                ("además habíaон", ["foreign letters"]),
            ],
        )

    def test_failed_or_cancelled_run_keeps_previous_record(self):
        self.run_job(FakeEngine, language="th")
        before = self.p.recording(self.sid)["run"]

        class Boom(FakeEngine):
            def transcribe(self, path, language, prompt, clip=None):
                raise RuntimeError("boom")

        class Cancelling(FakeEngine):
            def transcribe(self, path, language, prompt, clip=None):
                FakeEngine.job.cancel()
                return super().transcribe(path, language, prompt, clip)

        for engine_cls in (Boom, Cancelling):
            self.run_job(engine_cls, language="en")
            self.assertEqual(self.p.recording(self.sid)["run"], before)

    def test_failure_keeps_old_lines(self):
        class Boom(FakeEngine):
            def transcribe(self, path, language, prompt, clip=None):
                def gen():
                    yield seg(0, "partial")
                    raise RuntimeError("boom")

                return 4.0, gen()

        st = self.run_job(Boom).status()
        self.assertEqual(st["phase"], "error")
        self.assertIn("boom", st["error"])
        self.assertEqual([t for _, t in texts(self.p)], ["old"])
        self.assertNotIn("run", self.p.recording(self.sid))

    def test_cancel_keeps_old_lines(self):
        class Cancelling(FakeEngine):
            def transcribe(self, path, language, prompt, clip=None):
                def gen():
                    yield seg(0, "first")
                    FakeEngine.job.cancel()
                    yield seg(1, "second")

                return 4.0, gen()

        st = self.run_job(Cancelling).status()
        self.assertEqual(st["phase"], "cancelled")
        self.assertEqual([t for _, t in texts(self.p)], ["old"])

    def test_cuda_failure_falls_back_to_cpu(self):
        class Cuda(FakeEngine):
            def __init__(self, *a):
                self.device = "cuda"

            def use_cpu(self):
                self.device = "cpu"

            def transcribe(self, path, language, prompt, clip=None):
                if self.device == "cuda":
                    raise RuntimeError("cuda died")
                return super().transcribe(path, language, prompt, clip)

        st = self.run_job(Cuda).status()
        self.assertEqual((st["phase"], st["device"]), ("done", "cpu"))
        self.assertIn("cuda died", st["note"])
        self.assertEqual([t for _, t in texts(self.p)], ["hello", "world"])

    def test_crash_mid_run_on_the_gpu_finishes_on_the_processor(self):
        job = self.run_job(IsolatedEngine, model="crash-mid-run")
        st = job.status()
        self.assertEqual((st["phase"], st["device"]), ("done", "cpu"), st.get("error"))
        self.assertIn("stopped unexpectedly", st["note"])
        self.assertTrue(all(t.startswith("cpu ") for _, t in texts(self.p)))

    def test_after_a_crash_the_next_run_gets_a_fresh_engine(self):
        job = Job(self.p, IsolatedEngine)
        for want in ("error", "done"):
            self.assertEqual(
                job.start({"recordings": [self.sid], "model": "crash-once", "device": "cpu"}),
                {"ok": True},
            )
            job._thread.join(10)
            self.assertEqual(job.status()["phase"], want, job.status().get("error"))
        self.assertTrue(all(t.startswith("cpu ") for _, t in texts(self.p)))

    def test_cancel_with_the_child_process_keeps_old_lines_and_the_engine_usable(self):
        job = Job(self.p, IsolatedEngine)
        for cancel in (True, False):
            self.assertEqual(
                job.start({"recordings": [self.sid], "model": "slow", "device": "cpu"}),
                {"ok": True},
            )
            while cancel and not job.status().get("recent"):
                time.sleep(0.02)
            if cancel:
                job.cancel()
            job._thread.join(10)
            self.assertEqual(job.status()["phase"], "cancelled" if cancel else "done")
            self.assertEqual(len(texts(self.p)), 1 if cancel else 40)

    def test_crash_on_the_processor_ends_the_run_with_an_error(self):
        st = self.run_job(IsolatedEngine, model="crash-always", device="cpu").status()
        self.assertEqual(st["phase"], "error")
        self.assertIn("stopped unexpectedly", st["error"])
        self.assertEqual([t for _, t in texts(self.p)], ["old"])

    def test_start_validation(self):
        class Missing(FakeEngine):
            available = staticmethod(lambda: False)

        self.assertIn(
            "not installed", Job(self.p, Missing).start({"recordings": [self.sid]})["error"]
        )
        self.assertEqual(
            Job(self.p, FakeEngine).start({"recordings": ["nope"]}),
            {"error": "Choose at least one recording"},
        )
        self.assertEqual(Job(self.p, FakeEngine).status(), {})

    def test_thai_model_must_be_installed(self):
        err = Job(self.p, FakeEngine).start({"recordings": [self.sid], "model": "typhoon"})["error"]
        self.assertIn("is not downloaded", err)
        folder = convert_model.output_dir("typhoon", self.p.dir)
        folder.mkdir(parents=True)
        for f in MODEL_FILES:
            (folder / f).write_bytes(b"")
        loaded = []

        class Recording(FakeEngine):
            def __init__(self, model_name, *a):
                loaded.append(model_name)
                super().__init__(model_name, *a)

        job = Job(self.p, Recording)
        self.assertEqual(job.start({"recordings": [self.sid], "model": "typhoon"}), {"ok": True})
        job._thread.join(10)
        self.assertEqual(loaded, [str(folder)])
        self.assertEqual(job.status()["model"], "typhoon")


class BadFileTest(unittest.TestCase):
    """Damaged, empty, and incomplete files between good ones, read by the real decoder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = Project(Path(tmp.name) / "work")
        whole = compressed(Path(tmp.name) / "whole.flac", "flac")
        for name, data in (
            ("first.wav", wav()),
            ("empty.wav", b""),
            ("damaged.mp3", bytes(range(256)) * 40),
            ("cut.flac", whole[: len(whole) * 6 // 10]),
            ("last.wav", wav()),
        ):
            upload(self.p, name, data)
        self.ids = [r["id"] for r in self.p.state()["recordings"]]
        for rid in self.ids:
            self.p.replace_lines(rid, [seg(0, "old")])

    def run_job(self, engine_cls, **opts):
        job = Job(self.p, engine_cls)
        self.assertEqual(
            job.start({"recordings": self.ids, "model": "reads", **opts}), {"ok": True}
        )
        job._thread.join(30)
        return job.status()

    def check(self, st, changed):
        self.assertEqual((st["phase"], st["note"]), ("done", ""), st.get("error"))
        self.assertEqual([u[:2] for u in st["unread"]], [
            [self.ids[1], "empty"], [self.ids[2], "damaged"], [self.ids[3], "cut"],
        ])  # fmt: skip
        why = [u[2] for u in st["unread"]]
        self.assertEqual(why[0], "The file is empty.")
        self.assertIn("No audio could be read", why[1])
        self.assertIn("damaged or incomplete after 00:0", why[2])
        old = [rid for rid, text in texts(self.p) if text == "old"]
        self.assertEqual(old, [i for i in self.ids if i not in changed])

    def test_the_good_ones_are_transcribed_and_a_bad_one_is_no_graphics_failure(self):
        # this engine says it is on a graphics card, and has no use_cpu to fall back with
        self.check(self.run_job(IsolatedEngine), [self.ids[0], self.ids[4]])

    def test_a_check_for_missed_speech_goes_on_too(self):
        class Checking(FakeEngine):
            def voice(self, path):
                list(audio.frames(path))
                return self.speech

        self.check(self.run_job(Checking, check=True), self.ids[:0])
        speech = [bool(self.p.recording(i).get("speech")) for i in self.ids]
        self.assertEqual(speech, [True, False, False, False, True])

    def test_splitting_speakers_goes_on_too(self):
        for rid in self.ids:
            self.p.update_recording(rid, split=True)

        def turns(path, data_dir, cancelled):
            list(audio.frames(path))
            return [[0.0, 4.0, 0]]

        with (
            mock.patch.object(diarize, "diarizer_state", return_value="installed"),
            mock.patch.object(diarize, "turns", turns),
        ):
            st = self.run_job(FakeEngine)
        self.assertEqual((st["phase"], st["failed"], len(st["unread"])), ("done", None, 3))

    def test_a_file_that_cannot_be_opened_is_not_called_damaged(self):
        denied = PermissionError(13, "Permission denied")
        with mock.patch("builtins.open", side_effect=denied):
            with self.assertRaisesRegex(
                audio.BadAudio, r"could not be opened \(Permission denied\)"
            ):
                list(audio.frames(self.p.audio(self.ids[0])[0]))

    def test_a_missing_audio_copy_is_named_too(self):
        self.p.audio(self.ids[0])[0].unlink()
        st = self.run_job(IsolatedEngine)
        self.assertEqual(st["unread"][0][2], "The audio file for first is missing.")
        self.assertEqual(st["phase"], "done")


class StopTest(unittest.TestCase):
    setUp = JobTest.setUp

    def test_stop_ends_a_run_at_any_moment_and_the_next_run_works(self):
        job = Job(self.p, IsolatedEngine)
        for model in ("hang-load", "hang-read", "hang-voice"):
            with self.subTest(model=model):
                start = {"recordings": [self.sid], "model": model, "device": "cpu"}
                self.assertEqual(job.start(start), {"ok": True})
                time.sleep(2)  # the child is up and at its long step
                t = time.time()
                job.cancel()
                job._thread.join(10)
                self.assertLess(time.time() - t, 5.0)
                st = job.status()
                self.assertEqual((st["phase"], st["running"], st["note"]), ("cancelled", False, ""))
                self.assertEqual([t for _, t in texts(self.p)], ["old"])
        job.start({"recordings": [self.sid], "model": "ok", "device": "cpu"})
        job._thread.join(10)
        self.assertEqual(job.status()["phase"], "done")


class StopOrderTest(unittest.TestCase):
    setUp = JobTest.setUp

    def test_the_child_is_gone_when_the_run_shows_as_stopped(self):
        job, children, alive = None, [], []

        class Late(IsolatedEngine):
            def _start(self, prefer_cpu):
                super()._start(prefer_cpu)
                children.append(self._proc)

            def _segments(self):
                for i, segment in enumerate(super()._segments()):
                    if i == 1:  # it completes the first Line, so the job looks next
                        job.cancel()
                    yield segment

        job = Job(self.p, Late)
        real = job._set

        def record(**kw):
            if kw.get("running") is False:
                alive.extend(child.is_alive() for child in children)
            real(**kw)

        job._set = record
        job.start({"recordings": [self.sid], "model": "slow", "device": "cpu"})
        job._thread.join(10)
        self.assertEqual((job.status()["phase"], alive), ("cancelled", [False]))


class WarningTest(unittest.TestCase):
    setUp = JobTest.setUp

    def test_warnings_add_up_and_a_later_run_on_the_same_engine_repeats_them(self):
        class Slow(FakeEngine):
            def __init__(self, model_name, prefer_cpu, on_status, cancelled=None):
                self.device = "cpu"
                on_status(note="Could not use the graphics card.")

            def voice(self, path):
                raise RuntimeError("vad broke")

        job = Job(self.p, Slow)
        for _ in range(2):
            job.start({"recordings": [self.sid], "model": "m"})
            job._thread.join(10)
            note = job.status()["note"]
            self.assertTrue(note.startswith("Could not use the graphics card. Could not check a"))


class SplitJobTest(unittest.TestCase):
    TURNS = [[0.0, 1.0, 0], [1.0, 4.0, 1]]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = Project(Path(tmp.name))
        upload(self.p, "call.wav", wav())
        self.rid = self.p.state()["recordings"][0]["id"]
        self.p.replace_lines(self.rid, [seg(0, "old")])
        self.p.update_recording(self.rid, split=True)
        self.state = self.patch(diarize, "diarizer_state", return_value="installed")
        self.turns = self.patch(diarize, "turns", return_value=self.TURNS)

    def patch(self, *args, **kw):
        patcher = mock.patch.object(*args, **kw)
        self.addCleanup(patcher.stop)
        return patcher.start()

    class Talking(FakeEngine):
        segments = [
            {
                **seg(0, "question answer"),
                "end": 2.0,
                "words": [w(" question", 0.0, 1.0), w(" answer", 1.0, 2.0)],
            }
        ]

    def job(self, engine_cls=None, **opts):
        job = Job(self.p, engine_cls or self.Talking)
        FakeEngine.job = job
        got = job.start({"recordings": [self.rid], "model": "m", **opts})
        if got == {"ok": True}:
            job._thread.join(10)
        return job, got

    def said(self):
        st = self.p.state()
        names = {s["id"]: s["name"] for s in st["speakers"]}
        return [(names[ln["spk"]], ln["text"]) for ln in st["lines"]]

    def test_success_splits_into_speakers(self):
        job, _ = self.job()
        self.assertEqual(job.status()["phase"], "done", job.status().get("error"))
        self.assertEqual(self.said(), [("Speaker 1", "question"), ("Speaker 2", "answer")])
        self.turns.assert_called_once()
        self.assertEqual(len(self.p.turns(self.rid)), 2)

    def test_the_message_names_the_recording(self):
        seen = []

        def turns(path, data_dir, cancelled):
            seen.append(FakeEngine.job.status()["message"])
            return self.TURNS

        self.turns.side_effect = turns
        self.job()
        self.assertEqual(seen, ["Finding who speaks in call…"])

    def test_no_speakers_found_skips_the_recording_and_goes_on(self):
        upload(self.p, "next.wav", wav())
        other = self.p.state()["recordings"][1]["id"]
        self.p.rename_speaker(self.p.recording(other)["speaker"], "Typed")
        self.turns.return_value = []
        transcribed = []

        class Watching(self.Talking):
            def transcribe(self, path, language, prompt, clip=None):
                transcribed.append(path.stem)
                return super().transcribe(path, language, prompt, clip)

        before = self.p.recording(self.rid)
        job = Job(self.p, Watching)
        job.start({"recordings": [self.rid, other], "model": "m"})
        job._thread.join(10)
        st = job.status()
        self.assertEqual((st["phase"], st["skipped"], st["failed"]), ("done", [self.rid], None))
        self.assertEqual(transcribed, [other])
        self.assertEqual(self.p.recording(self.rid), before)
        self.assertEqual(self.said()[0], ("call", "old"))

    def test_unreadable_tool_output_keeps_typed_names(self):
        self.job()
        self.p.rename_speaker(self.p.state()["speakers"][0]["id"], "Alex")
        before = self.p.state()
        self.turns.side_effect = lambda *a: diarize.parse_turns("0.0 --> 5.0 SPEAKER_00\n")
        self.assertEqual(self.job()[0].status()["skipped"], [self.rid])
        self.assertEqual(self.p.state(), before)

    def test_listen_leaves_out_the_time_spent_finding_who_speaks(self):
        seen = []

        def turns(path, data_dir, cancelled):
            time.sleep(0.3)
            seen.append(FakeEngine.job.status())
            return self.TURNS

        self.turns.side_effect = turns
        st = self.job()[0].status()
        self.assertGreaterEqual(st["elapsed"] - st["listen"], 0.3)
        self.assertLess(seen[0]["listen"], 0.2)

    def test_only_a_splitting_error_is_marked_as_one(self):
        class Boom(self.Talking):
            def transcribe(self, path, language, prompt, clip=None):
                raise RuntimeError("boom")

        st = self.job(Boom)[0].status()
        self.assertEqual((st["phase"], st["failed"]), ("error", None))
        self.turns.side_effect = RuntimeError("tool broke")
        self.assertEqual(self.job()[0].status()["failed"], "split")

    def test_a_part_of_a_split_recording_never_run_gets_one_speaker(self):
        self.p.replace_lines(self.rid, [], turns=[])
        self.assertEqual(self.p.state()["speakers"], [])

        class Twice(FakeEngine):
            segments = [seg(0, "question"), seg(5, "answer")]

        job = self.job(Twice, start=0, end=10)[0]
        self.assertEqual(job.status()["phase"], "done", job.status().get("error"))
        self.assertEqual(self.said(), [("Speaker 1", "question"), ("Speaker 1", "answer")])

    def test_diarizer_failure_is_an_error_and_keeps_the_lines(self):
        self.turns.side_effect = RuntimeError("tool broke")
        st = self.job()[0].status()
        self.assertEqual(st["phase"], "error")
        self.assertIn("tool broke", st["error"])
        self.assertEqual(self.said(), [("call", "old")])

    def test_cancel_during_the_diarizer_keeps_the_lines(self):
        def turns(path, data_dir, cancelled):
            FakeEngine.job.cancel()
            self.assertTrue(cancelled())

        self.turns.side_effect = turns
        self.assertEqual(self.job()[0].status()["phase"], "cancelled")
        self.assertEqual(self.said(), [("call", "old")])

    def test_the_diarizer_runs_once_when_the_graphics_card_fails(self):
        class Cuda(self.Talking):
            def __init__(self, *a):
                self.device = "cuda"

            def use_cpu(self):
                self.device = "cpu"

            def transcribe(self, path, language, prompt, clip=None):
                if self.device == "cuda":
                    raise RuntimeError("cuda died")
                return super().transcribe(path, language, prompt, clip)

        self.assertEqual(self.job(Cuda)[0].status()["phase"], "done")
        self.turns.assert_called_once()

    def test_not_installed_stops_a_full_run_only(self):
        self.state.return_value = "missing"
        got = self.job()[1]
        self.assertIn("call", got["error"])
        self.assertIn("Download speaker splitting in step 1", got["error"])
        self.state.return_value = "unsupported"
        self.assertIn("not available", self.job()[1]["error"])
        self.assertEqual(self.job(check=True)[1], {"ok": True})
        self.assertEqual(self.job(start=0, end=2)[1], {"ok": True})
        self.turns.assert_not_called()

    def test_stretch_uses_the_stored_turns(self):
        self.job()
        self.p.rename_speaker(self.p.state()["speakers"][1]["id"], "Billie")
        self.turns.reset_mock()
        job, _ = self.job(start=0, end=3)
        self.assertEqual(job.status()["phase"], "done", job.status().get("error"))
        self.turns.assert_not_called()
        self.assertEqual(self.said(), [("Speaker 1", "question"), ("Billie", "answer")])


if __name__ == "__main__":
    unittest.main()
