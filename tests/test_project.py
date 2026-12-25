import errno
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from helpers import hold_open, pw, seg, texts, upload, wav

from transcribey import project
from transcribey.project import Project


class ProjectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "work"
        self.p = Project(self.dir)
        self.addCleanup(self.tmp.cleanup)

    def two(self):
        upload(self.p, "1-a.wav", wav()), upload(self.p, "2-b.wav", wav())
        a, b = [r["id"] for r in self.p.state()["recordings"]]
        self.p.replace_lines(a, [seg(0, "hello"), seg(5, "world")])
        self.p.replace_lines(b, [seg(2, "other")])
        return a, b

    def said_by(self, rid):
        return self.p.recording(rid)["speaker"]

    def order(self):
        return [ln["text"] for ln in self.p.state()["lines"]]

    def unzipped(self, kind):
        body, ctype = self.p.export(kind)
        self.assertEqual(ctype, "application/zip")
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            self.assertEqual({i.compress_type for i in z.infolist()}, {zipfile.ZIP_DEFLATED})
            return [(n, z.read(n).decode("utf-8")) for n in z.namelist()]

    def test_separate_order_is_saved_and_reset(self):
        self.two()
        self.assertIs(self.p.state()["separate"], False)
        self.p.set_separate(True)
        q = Project(self.dir)
        self.assertIs(q.state()["separate"], True)
        self.assertEqual([ln["text"] for ln in q.state()["lines"]], ["hello", "world", "other"])
        self.p.set_separate(False)
        self.assertEqual(self.order(), ["hello", "other", "world"])
        self.p.set_separate(True)
        self.p.reset()
        self.assertIs(self.p.state()["separate"], False)

    def test_project_file_without_separate(self):
        self.two()
        f = self.dir / "project.json"
        d = json.loads(f.read_text(encoding="utf-8"))
        del d["separate"]
        f.write_text(json.dumps(d), encoding="utf-8")
        self.assertIs(Project(self.dir).state()["separate"], False)

    def test_separate_downloads_one_file_per_recording(self):
        a, b = self.two()
        mixed = {k: self.p.export(k) for k in ("txt", "srt", "json")}
        self.p.set_separate(True)
        self.p.set_separate(False)
        self.assertEqual({k: self.p.export(k) for k in mixed}, mixed)
        self.p.set_separate(True)
        for rid, name in ((a, "Call"), (b, "call")):
            self.p.update_recording(rid, name=name)
        self.assertEqual(
            self.unzipped("txt"),
            [
                ("Call.txt", "[00:00] Call: hello\n[00:05] Call: world\n"),
                ("call (2).txt", "[00:02] call: other\n"),
            ],
        )
        self.p.update_recording(a, name="a/b: c. ")
        self.p.update_recording(b, name="ประชุมทีม")
        self.assertEqual([n for n, _ in self.unzipped("srt")], ["a_b_ c.srt", "ประชุมทีม.srt"])
        self.assertEqual(json.loads(self.unzipped("json")[1][1])[0]["text"], "other")
        self.p.update_recording(a, name="..")
        self.assertEqual(self.unzipped("txt")[0][0], "recording.txt")
        self.p.update_recording(a, name="x" * 300)
        self.assertEqual(self.unzipped("txt")[0][0], "x" * 80 + ".txt")
        self.p.update_recording(a, name="ก" * 300)
        self.p.update_recording(b, name="ก" * 300 + "ข")
        files = [n for n, _ in self.unzipped("json")]
        self.assertEqual(files, ["ก" * 80 + ".json", "ก" * 80 + " (2).json"])
        self.assertTrue(all(len(n.encode("utf-8")) <= 255 for n in files))
        self.p.update_recording(a, name=".. .notes")
        self.p.update_recording(b, name="y" * 79 + ". tail")
        self.assertEqual([n for n, _ in self.unzipped("txt")], ["notes.txt", "y" * 79 + ".txt"])

    def test_separate_with_lines_in_one_recording_is_one_plain_file(self):
        upload(self.p, "1-a.wav", wav()), upload(self.p, "2-b.wav", wav())
        self.p.replace_lines(self.p.state()["recordings"][0]["id"], [seg(0, "hello")])
        self.p.set_separate(True)
        self.assertEqual(self.p.export("txt"), ("[00:00] a: hello\n", "text/plain"))

    def test_upload_and_dedup(self):
        self.assertEqual(upload(self.p, "1-tester.wav", wav()), ["tester"])
        self.assertEqual(upload(self.p, "2-tester.wav", wav()), ["tester (2)"])
        sid = self.p.state()["recordings"][0]["id"]
        self.assertEqual(self.p.audio(sid)[1], "audio/wav")
        self.assertEqual(self.p.recording(sid)["name"], "tester")
        by = {s["id"]: s["name"] for s in self.p.state()["speakers"]}
        self.assertEqual(by[self.said_by(sid)], "tester")

    def test_zip_and_bad_uploads(self):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("1-a.wav", wav()), z.writestr("2-b.wav", wav()), z.writestr("notes.txt", "x")
        self.assertEqual(upload(self.p, "rec.zip", b.getvalue()), ["a", "b"])
        with self.assertRaisesRegex(ValueError, "not an audio file or .zip"):
            upload(self.p, "x.txt", b"hi")
        with self.assertRaisesRegex(ValueError, "not a valid .zip"):
            upload(self.p, "bad.zip", b"not a zip")
        with self.assertRaisesRegex(ValueError, "No audio files were found inside empty.zip"):
            e = io.BytesIO()
            zipfile.ZipFile(e, "w").writestr("a.txt", "x")
            upload(self.p, "empty.zip", e.getvalue())
        self.assertEqual(list(self.dir.glob("*.tmp")), [])

    def test_edits_persist(self):
        a, b = self.two()
        l1 = self.p.state()["lines"][0]["id"]
        self.p.edit_lines(
            [{"id": l1, "text": "HELLO", "ok": True, "start": 0.123, "end": -1}, {"id": "nope"}]
        )
        new = self.p.add_line_after(l1)
        self.assertIsNone(self.p.add_line_after("nope"))
        self.p.delete_line(self.p.state()["lines"][-1]["id"])
        self.p.rename_speaker(self.said_by(a), "  Alice ")
        self.p.rename_speaker(self.said_by(b), "   ")
        q = Project(self.dir)
        first = q.state()["lines"][0]
        self.assertEqual(
            (first["text"], first["ok"], first["start"], first["end"]), ("HELLO", True, 0.12, 1.0)
        )
        self.assertIn(new["id"], [ln["id"] for ln in q.state()["lines"]])
        self.assertEqual([s["name"] for s in q.state()["speakers"]], ["Alice", "b"])
        path = q.audio(b)[0]
        q.remove_recording(b)
        self.assertFalse(path.exists())
        r = Project(self.dir)
        self.assertEqual([s["id"] for s in r.state()["recordings"]], [a])
        self.assertEqual([s["name"] for s in r.state()["speakers"]], ["Alice"])
        self.assertTrue(all(ln["rec"] == a for ln in r.state()["lines"]))

    def test_replace_lines_only_that_speaker(self):
        a, b = self.two()
        self.p.replace_lines(a, [seg(9, "new")], duration=12.5)
        self.assertEqual(texts(Project(self.dir)), [(b, "other"), (a, "new")])
        self.assertEqual(self.p.recording(a)["duration"], 12.5)
        self.p.replace_lines("gone", [seg(0, "x")])
        self.assertEqual(len(self.p.state()["lines"]), 2)

    def test_replace_stretch_swaps_only_the_lines_whose_midpoint_is_inside(self):
        a, b = self.two()
        self.p.replace_lines(
            a,
            [seg(0, "a"), seg(5, "b"), seg(8.4, "edge"), seg(10, "c"), seg(20, "d")],
            30.0,
            {"model": "m"},
            [[0.0, 25.0]],
        )
        self.p.dismiss_missed(a, 6, 8)
        by = {ln["text"]: ln["id"] for ln in self.p.state()["lines"]}
        self.p.edit_lines([{"id": by["a"], "text": "a fixed"}, {"id": by["d"], "ok": True}])
        self.p.replace_stretch(a, 9, 12, [seg(8, "outside"), seg(9.6, "new1"), seg(11, "new2")])
        st = Project(self.dir).state()
        self.assertEqual(
            [ln["text"] for ln in st["lines"] if ln["rec"] == a],
            ["a fixed", "b", "edge", "new1", "new2", "d"],
        )
        self.assertEqual([ln["text"] for ln in st["lines"] if ln["rec"] == b], ["other"])
        new = {ln["text"]: ln for ln in st["lines"]}
        self.assertEqual((new["a fixed"]["edited"], new["d"]["ok"]), (True, True))
        self.assertEqual(
            (new["new1"]["ok"], new["new1"]["edited"], new["new1"]["id"] in by.values()),
            (False, False, False),
        )
        sp = self.p.recording(a)
        self.assertEqual(
            (sp["run"], sp["speech"], sp["dismissed"], sp["duration"]),
            ({"model": "m"}, [[0.0, 25.0]], [[6, 8]], 30.0),
        )
        self.p.replace_stretch("gone", 0, 99, [seg(0, "x")])
        self.assertEqual(len(self.p.state()["lines"]), 7)

    def test_touched_speakers_are_reported(self):
        a, b = self.two()

        def touched():
            return {s["id"]: s["touched"] for s in self.p.state()["recordings"]}

        self.assertEqual(touched(), {a: False, b: False})
        la, lb = [ln["id"] for ln in self.p.state()["lines"] if ln["text"] in ("hello", "other")]
        self.p.edit_lines([{"id": la, "text": "hello there"}, {"id": lb, "ok": True}])
        self.assertEqual(touched(), {a: True, b: True})
        self.p.edit_lines([{"id": la, "text": "hello"}, {"id": lb, "ok": False}])
        self.assertEqual(touched(), {a: False, b: False})
        self.p.edit_lines([{"id": self.p.add_line_after(lb)["id"], "text": "added by hand"}])
        self.assertEqual(touched(), {a: False, b: True})
        self.p.delete_line([ln["id"] for ln in self.p.state()["lines"] if ln["text"] == "world"][0])
        self.assertEqual(touched(), {a: True, b: True})
        self.p.replace_lines(a, [seg(0, "fresh")])
        self.assertEqual(touched(), {a: False, b: True})

    def test_run_record_is_cleared_with_the_last_line(self):
        a, _ = self.two()
        self.p.replace_lines(a, [seg(0, "only")], run={"model": "m", "language": "th", "at": 1.0})
        self.p.delete_line(next(ln["id"] for ln in self.p.state()["lines"] if ln["rec"] == a))
        self.assertNotIn("run", Project(self.dir).recording(a))

    def test_missed_speech_is_voice_no_line_covers_for_two_seconds_or_more(self):
        a, b = self.two()
        speech = [[0, 10], [20, 21], [30, 40], [50, 53], [60, 64]]
        self.p.replace_lines(
            a,
            [
                seg(0, "x"),
                seg(5, "y"),
                seg(31, "z"),
                seg(51.5, "w"),
                {"start": 58, "end": 61, "text": "v"},
            ],
            speech=speech,
        )

        def missed(sid):
            return next(
                s["missed"] for s in Project(self.dir).state()["recordings"] if s["id"] == sid
            )

        self.assertEqual(
            missed(a),
            [
                {"start": 1, "end": 5},
                {"start": 6, "end": 10},
                {"start": 32, "end": 40},
                {"start": 61, "end": 64},
            ],
        )
        self.assertEqual(missed(b), [])

    def test_dismissed_missed_speech_stays_gone_until_the_next_full_run(self):
        a, _ = self.two()
        self.p.replace_lines(a, [seg(0, "x")], speech=[[0, 30]])

        def missed():
            return next(
                s["missed"] for s in Project(self.dir).state()["recordings"] if s["id"] == a
            )

        self.assertEqual(missed(), [{"start": 1, "end": 30}])
        self.p.dismiss_missed(a, 1.001, 29.999)
        self.assertEqual(missed(), [])
        self.p.replace_lines(a, [seg(0, "x")])
        self.assertEqual(missed(), [{"start": 1, "end": 30}])

    def test_dismissing_one_missed_stretch_keeps_the_others(self):
        a, _ = self.two()
        self.p.replace_lines(a, [seg(0, "x"), seg(5, "y")], speech=[[0, 30]])
        self.p.dismiss_missed(a, 6, 30)
        self.assertEqual(self.p.state()["recordings"][0]["missed"], [{"start": 1, "end": 5}])
        self.p.dismiss_missed("nope", 1, 5)

    def test_add_line_at_covers_the_missed_stretch(self):
        a, b = self.two()
        self.p.replace_lines(a, [seg(0, "x")], speech=[[0, 30]])
        line = self.p.add_line_at(a, 1, 30)
        self.assertEqual(
            (line["spk"], line["start"], line["end"], line["text"], line["orig"]),
            (self.said_by(a), 1, 30, "", ""),
        )
        st = Project(self.dir).state()
        self.assertIn(line["id"], [ln["id"] for ln in st["lines"]])
        self.assertEqual(st["recordings"][0]["missed"], [])
        self.assertIsNone(self.p.add_line_at("nope", 1, 5))
        self.assertIsNone(self.p.add_line_at(b, 5, 5))

    def test_set_speech_saves_only_the_voice_record(self):
        a, b = self.two()
        self.p.dismiss_missed(a, 1, 5)
        before = self.p.state()
        self.p.set_speech(a, [[0, 30]])
        self.p.set_speech("nope", [[0, 1]])
        after = Project(self.dir).state()
        self.assertEqual(after["lines"], before["lines"])

        def strip(st):
            return [
                {k: v for k, v in s.items() if k not in ("speech", "missed")}
                for s in st["recordings"]
            ]

        self.assertEqual(strip(after), strip(before))
        self.assertEqual(after["recordings"][0]["speech"], [[0, 30]])
        self.assertEqual(after["recordings"][0]["missed"], [{"start": 6, "end": 30}])
        self.assertNotIn("speech", after["recordings"][1])

    def test_speaker_without_speech_has_no_missed_speech_and_exports_ignore_it(self):
        a, b = self.two()
        before = [self.p.export(k) for k in ("txt", "srt", "json")]
        self.assertEqual([s["missed"] for s in self.p.state()["recordings"]], [[], []])
        self.p.replace_lines(a, [seg(0, "hello"), seg(5, "world")], speech=[[0, 30]])
        self.assertEqual(
            self.p.state()["recordings"][0]["missed"],
            [{"start": 1, "end": 5}, {"start": 6, "end": 30}],
        )
        self.assertEqual([self.p.export(k) for k in ("txt", "srt", "json")], before)
        self.p.replace_lines(a, [seg(0, "again")])
        self.assertEqual(self.p.recording(a)["speech"], [[0, 30]])

    def test_every_line_carries_its_review_flags(self):
        upload(self.p, "1-a.wav", wav())
        sid = self.p.state()["recordings"][0]["id"]
        self.p.replace_lines(
            sid,
            [
                seg(0, "สวัสดีครับ"),
                seg(1, "ฟังไม่ชัด", conf=-1.2),
                seg(2, "อีเขียบ อีเขียบ อีเขียบ"),
                seg(3, "Essential Principal เลยนะเว้ย"),
                seg(4, "OK นะ"),
                seg(5, "แก้ทีหลัง"),
            ],
        )
        ids = {ln["text"]: ln["id"] for ln in self.p.state()["lines"]}
        self.p.edit_lines(
            [
                {"id": ids["อีเขียบ อีเขียบ อีเขียบ"], "text": "อีกแล้ว"},
                {"id": ids["แก้ทีหลัง"], "text": "แก้แล้ว"},
            ]
        )
        added = self.p.add_line_after(ids["แก้ทีหลัง"])["id"]
        self.p.edit_lines([{"id": added, "text": "พิมพ์เอง"}])
        self.p.add_line_after(added)
        flags = {
            ln["text"]: (ln["unsure"], ln["mixed"], ln["edited"])
            for ln in Project(self.dir).state()["lines"]
        }
        self.assertEqual(
            flags,
            {
                "สวัสดีครับ": (False, False, False),
                "ฟังไม่ชัด": (False, False, False),
                "อีกแล้ว": (False, False, True),
                "Essential Principal เลยนะเว้ย": (False, True, False),
                "OK นะ": (False, True, False),
                "แก้แล้ว": (False, False, True),
                "พิมพ์เอง": (False, False, True),
                "": (False, False, False),
            },
        )

    def test_old_lines_without_new_fields_get_flags(self):
        self.dir.mkdir(exist_ok=True)
        (self.dir / "project.json").write_text(
            json.dumps(
                {
                    "speakers": [
                        {
                            "id": "s1",
                            "name": "Old",
                            "file": "s1.flac",
                            "ext": ".flac",
                            "duration": None,
                            "source": "1-Old.flac",
                        }
                    ],
                    "lines": [
                        {
                            "id": "l2",
                            "spk": "s1",
                            "start": 1.0,
                            "end": 2.0,
                            "text": "hi there",
                            "conf": -1.5,
                            "ok": False,
                        }
                    ],
                    "seq": 2,
                }
            )
        )
        line = Project(self.dir).state()["lines"][0]
        self.assertEqual((line["unsure"], line["mixed"], line["edited"]), (False, False, False))

    def lined(self, text, words, **kw):
        upload(self.p, "1-a.wav", wav())
        sid = self.p.state()["recordings"][0]["id"]
        self.p.replace_lines(sid, [{**seg(0, text, **kw), "words": words}])
        return Project(self.dir).state()["lines"][0]

    def saved(self, *lines):
        upload(self.p, "1-a.wav", wav())
        sid = self.p.state()["recordings"][0]["id"]
        self.p.replace_lines(
            sid,
            [
                {
                    "start": i * 10.0,
                    "end": i * 10.0 + kw.pop("length", 5.0),
                    "text": text,
                    "conf": kw.pop("conf", -0.1),
                    **kw,
                }
                for i, (text, kw) in enumerate(lines)
            ],
        )
        return {ln["text"]: ln for ln in Project(self.dir).state()["lines"]}

    def test_each_cause_gives_its_own_reason(self):
        got = self.saved(
            ("fine words", dict(length=2.0, words=[pw(" fine"), pw(" words", 0.1)])),
            ("อีเขียบ" * 4, dict()),
            ("สวัสดี こんにちは", dict()),
            ("สวัสดีครับผมชื่อสมชายยินดีที่ได้รู้จัก", dict(length=1.0)),
            ("old flag", dict(suspect=True, length=2.0)),
            ("fine", dict(length=2.0)),
        )
        self.assertEqual(
            {t: (ln["reasons"], ln["unsure"]) for t, ln in got.items()},
            {
                "fine words": (["unsure word"], True),
                "อีเขียบ" * 4: (["repeated phrase"], True),
                "สวัสดี こんにちは": (["foreign letters"], True),
                "สวัสดีครับผมชื่อสมชายยินดีที่ได้รู้จัก": (["timing"], True),
                "old flag": ([], False),
                "fine": ([], False),
            },
        )

    def test_several_reasons_come_in_the_stated_order(self):
        text = "x こんにちは" + "ก" * 40
        got = self.saved((text, dict(length=1.0, words=[pw("x", 0.1), pw(" " + text[2:])])))
        self.assertEqual(
            got[text]["reasons"], ["unsure word", "repeated phrase", "foreign letters", "timing"]
        )

    def test_long_line_with_far_too_little_text_is_missed_speech(self):
        got = self.saved(
            ("าง", dict(length=14.0)),
            ("นี้", dict(length=9.0)),
            ("a perfectly normal line of speech", dict(length=14.0)),
            ("เพ", dict(length=3.9)),
            ("เพ ", dict(length=4.0)),
        )
        self.assertEqual(
            {t: ln["reasons"] for t, ln in got.items()},
            {
                "าง": ["missed speech"],
                "นี้": ["missed speech"],
                "a perfectly normal line of speech": [],
                "เพ": [],
                "เพ ": ["missed speech"],
            },
        )
        self.assertTrue(got["าง"]["unsure"])

    def test_empty_line_added_at_a_missed_stretch_is_not_missed_speech(self):
        upload(self.p, "1-a.wav", wav())
        sid = self.p.state()["recordings"][0]["id"]
        added = self.p.add_line_at(sid, 10.0, 20.0)
        line = next(ln for ln in self.p.state()["lines"] if ln["id"] == added["id"])
        self.assertEqual((line["unsure"], line["reasons"]), (False, []))

    def test_missed_speech_comes_after_the_other_reasons_and_editing_clears_it(self):
        got = self.saved(
            ("x こんにちは", dict(length=10.0, words=[pw("x", 0.1), pw(" こんにちは")])),
            ("าง", dict(length=14.0)),
        )
        self.assertEqual(
            got["x こんにちは"]["reasons"], ["unsure word", "foreign letters", "missed speech"]
        )
        self.p.edit_lines([{"id": ln["id"], "text": t + " แก้"} for t, ln in got.items()])
        self.assertEqual([ln["reasons"] for ln in self.p.state()["lines"]], [[], []])

    def test_editing_clears_unsure_reasons_and_underlines(self):
        got = self.saved(
            ("a b", dict(words=[pw(" a", 0.1), pw(" b")])),
            ("こんにちは", dict()),
            ("hello", dict(conf=-1.2)),
        )
        self.p.edit_lines([{"id": ln["id"], "text": t + " แก้"} for t, ln in got.items()])
        for ln in Project(self.dir).state()["lines"]:
            self.assertEqual(
                (ln["unsure"], ln["reasons"], ln["unsure_words"]), (False, [], []), ln["text"]
            )

    def test_lines_typed_by_hand_are_never_unsure(self):
        got = self.saved(("first", dict()))
        new = self.p.add_line_after(got["first"]["id"])["id"]
        self.p.edit_lines([{"id": new, "text": "こんにちは " + "ก" * 40}])
        line = next(ln for ln in Project(self.dir).state()["lines"] if ln["id"] == new)
        self.assertEqual((line["unsure"], line["reasons"], line["unsure_words"]), (False, [], []))

    def test_line_with_a_word_under_the_cutoff_is_unsure_and_spans_that_word(self):
        line = self.lined("hello wrold again", [pw(" hello"), pw(" wrold", 0.2), pw(" again")])
        self.assertTrue(line["unsure"])
        self.assertEqual([line["text"][s:e] for s, e in line["unsure_words"]], ["wrold"])

    def test_spans_follow_repeated_words_in_order(self):
        line = self.lined("no no no", [pw(" no"), pw(" no", 0.1), pw(" no", 0.1)])
        self.assertEqual(line["unsure_words"], [[3, 5], [6, 8]])

    def test_touching_thai_pieces_make_one_unsure_word(self):
        line = self.lined("โดนดองครีม", [pw("โดน"), pw("ดอง", 0.25), pw("ครีม", 0.2)])
        self.assertEqual([line["text"][s:e] for s, e in line["unsure_words"]], ["ดองครีม"])

    def test_confident_words_are_not_unsure_whatever_the_line_confidence(self):
        line = self.lined("hello world", [pw(" hello"), pw(" world", 0.5)], conf=-2.0)
        self.assertEqual((line["unsure"], line["unsure_words"]), (False, []))

    def test_editing_the_text_clears_the_unsure_words(self):
        line = self.lined("hello wrold", [pw(" hello"), pw(" wrold", 0.2)])
        self.p.edit_lines([{"id": line["id"], "text": "hello world"}])
        line = self.p.state()["lines"][0]
        self.assertEqual((line["unsure"], line["unsure_words"]), (False, []))

    def test_words_are_stored_rounded_and_stay_out_of_exports(self):
        line = self.lined("hello", [pw(" hello", 0.123456)])
        self.assertEqual(line["words"], [pw(" hello", 0.123)])
        self.assertNotIn("words", self.p.export("json")[0])
        self.assertNotIn("0.123", self.p.export("txt")[0] + self.p.export("srt")[0])

    def test_reset_keeps_unrelated_files(self):
        self.two()
        (self.dir / "keep.txt").write_text("mine")
        self.p.reset()
        self.assertEqual(
            self.p.state(), {"recordings": [], "speakers": [], "lines": [], "separate": False}
        )
        self.assertTrue((self.dir / "keep.txt").exists())
        self.assertFalse((self.dir / "audio").exists() or (self.dir / "project.json").exists())

    def test_export(self):
        a, b = self.two()
        self.p.rename_speaker(self.said_by(a), "Alice")
        txt, ctype = self.p.export("txt")
        self.assertEqual(txt, "[00:00] Alice: hello\n[00:02] b: other\n[00:05] Alice: world\n")
        self.assertIn("00:00:00,000 --> 00:00:01,000", self.p.export("srt")[0])
        self.assertEqual(json.loads(self.p.export("json")[0])[1]["speaker"], "b")

    def test_loads_existing_project_json(self):
        self.dir.mkdir(exist_ok=True)
        (self.dir / "project.json").write_text(
            json.dumps(
                {
                    "speakers": [
                        {
                            "id": "s1",
                            "name": "Old",
                            "file": "s1.flac",
                            "ext": ".flac",
                            "duration": None,
                            "source": "1-Old.flac",
                        }
                    ],
                    "lines": [
                        {
                            "id": "l2",
                            "spk": "s1",
                            "start": 1.5,
                            "end": 2.0,
                            "text": "hi",
                            "orig": "hi",
                            "conf": -0.2,
                            "ok": True,
                        }
                    ],
                    "seq": 2,
                }
            )
        )
        q = Project(self.dir)
        self.assertEqual(q.export("txt")[0], "[00:01] Old: hi\n")
        self.assertEqual(q.add_line_after("l2")["id"], "l4")
        (self.dir / "project.json").write_text("{broken")
        self.assertEqual(Project(self.dir).state()["lines"], [])


class DataSafetyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.dir = self.tmp / "work"

    def audio(self):
        return {f.name: f.read_bytes() for f in (self.dir / "audio").glob("*")}

    def files(self):
        return [f.name for f in self.dir.rglob("*") if f.is_file() and f.name != "transcribey.lock"]

    def test_an_unreadable_project_file_is_kept_and_said(self):
        line = b'{"id":"l1","rec":"s1","spk":"p1","start":"0","end":1,"text":"a","ok":false}'
        broken_ones = (
            b"",
            b"{broken",
            b"null",
            b'{"recordings": []}',
            b"\xff\xfe",
            # valid JSON of the wrong shape
            b'{"recordings":5,"speakers":[],"lines":[]}',
            b'{"recordings":{},"speakers":[],"lines":[]}',
            b'{"recordings":[{}],"speakers":[],"lines":[]}',
            b'{"recordings":[{"id":"s1"}],"speakers":[],"lines":[]}',
            b'{"recordings":[],"speakers":[{"id":"p1"}],"lines":[]}',
            b'{"recordings":[],"speakers":[],"lines":[' + line + b"]}",
            b'{"recordings":[],"speakers":[],"lines":[],"seq":"7"}',
        )
        for i, broken in enumerate(broken_ones):
            with self.subTest(broken=broken):
                self.dir = self.tmp / str(i)
                self.dir.mkdir()
                (self.dir / "project.json").write_bytes(broken)
                out = io.StringIO()
                with redirect_stdout(out):
                    p = Project(self.dir)
                kept = [f for f in self.dir.glob("project.broken-*.json")]
                self.assertEqual([f.read_bytes() for f in kept], [broken])
                self.assertIn(kept[0].name, p.notice)
                self.assertIn(kept[0].name, out.getvalue())
                self.assertEqual(p.state()["recordings"], [])
                upload(p, "new.wav", wav())

    def test_a_project_file_that_cannot_be_opened_stops_the_start(self):
        (self.dir / "project.json").mkdir(parents=True)  # reading it raises OSError
        with self.assertRaises(OSError):
            Project(self.dir)
        self.assertTrue((self.dir / "project.json").is_dir())

    def test_an_upload_never_overwrites_an_audio_file(self):
        first = wav(1)
        upload(Project(self.dir), "alice.wav", first)
        (self.dir / "project.json").write_bytes(b"")
        with redirect_stdout(io.StringIO()):
            p = Project(self.dir)
        upload(p, "bob.wav", wav())
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("1-carol.wav", wav())
        upload(p, "craig.zip", z.getvalue())
        audio = self.audio()
        self.assertEqual((len(audio), audio["s1.wav"]), (3, first))

    def test_start_over_deletes_only_what_the_project_lists(self):
        first = wav(1)
        upload(Project(self.dir), "alice.wav", first)
        (self.dir / "project.json").write_bytes(b"")
        with redirect_stdout(io.StringIO()):
            p = Project(self.dir)
        upload(p, "bob.wav", wav())
        self.assertEqual(p.kept_audio(), str(self.dir / "audio"))
        p.reset()
        self.assertEqual(self.audio(), {"s1.wav": first})
        self.assertEqual(len(list(self.dir.glob("project.broken-*.json"))), 1)
        self.assertIsNone(p.notice)
        self.assertEqual(p.kept_audio(), str(self.dir / "audio"))

    def test_start_over_removes_the_audio_folder_when_it_lists_everything(self):
        p = Project(self.dir)
        upload(p, "a.wav", wav())
        self.assertIsNone(p.kept_audio())
        p.reset()
        self.assertFalse((self.dir / "audio").exists())

    def test_the_project_file_is_on_disk_before_it_replaces_the_old_one(self):
        p = Project(self.dir)
        upload(p, "a.wav", wav())
        done = []
        replace = os.replace

        def replaced(a, b):
            done.append("replace")
            replace(a, b)

        with mock.patch.object(os, "fsync", lambda fd: done.append("fsync")):
            with mock.patch.object(os, "replace", replaced):
                p.set_separate(True)
        self.assertEqual(done, ["fsync", "replace"])

    def test_an_upload_with_missing_bytes_leaves_nothing(self):
        p = Project(self.dir)
        data = wav(1)
        for name in ("cut.wav", "cut.zip"):
            with self.assertRaisesRegex(ValueError, f"{name}.*cut short"):
                p.add_upload(io.BytesIO(data[:100]), len(data), name)
        self.assertEqual((p.state()["recordings"], self.files()), ([], []))

    def two_tracks(self):
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("1-a.wav", wav()), f.writestr("2-b.wav", b"B" * 16)
        return z.getvalue()

    def assert_nothing_added(self, p, error, data):
        upload(p, "before.wav", wav())
        before, files = p.state(), sorted(self.files())
        with self.assertRaises(error):
            upload(p, "craig.zip", data)
        self.assertEqual((p.state(), sorted(self.files())), (before, files))
        self.assertEqual(Project(self.dir).state(), before)

    def test_a_zip_with_a_damaged_track_is_not_imported(self):
        damaged = self.two_tracks().replace(b"B" * 16, b"C" * 16)
        self.assert_nothing_added(Project(self.dir), ValueError, damaged)

    def test_a_zip_on_a_full_disk_is_not_imported(self):
        copy, calls = shutil.copyfileobj, []

        def full(src, dst, *args):
            calls.append(None)
            if len(calls) == 2:
                dst.write(b"half")
                raise OSError(errno.ENOSPC, "No space left on device")
            copy(src, dst, *args)

        with mock.patch.object(shutil, "copyfileobj", full):
            self.assert_nothing_added(Project(self.dir), OSError, self.two_tracks())

    def test_a_zip_that_cannot_be_saved_is_not_imported(self):
        p = Project(self.dir)
        upload(p, "before.wav", wav())
        before, files = p.state(), sorted(self.files())

        def full(fd):
            raise OSError(errno.ENOSPC, "No space left on device")

        with mock.patch.object(os, "fsync", full), self.assertRaises(OSError):
            upload(p, "craig.zip", self.two_tracks())
        self.assertEqual((p.state(), sorted(self.files())), (before, files))


class HeldAudioTest(unittest.TestCase):
    """Windows refuses to delete an audio copy that is still being sent to the player."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "work"
        self.p = Project(self.dir)
        patcher = mock.patch.object(project, "DELETE_WAIT", 0.2, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        upload(self.p, "a.wav", wav()), upload(self.p, "b.wav", wav())
        self.a, self.b = [r["id"] for r in self.p.state()["recordings"]]
        self.file = f"{self.a}.wav"
        (self.dir / "audio" / "older.wav").write_bytes(b"from a broken project")

    def audio(self):
        return sorted(f.name for f in (self.dir / "audio").glob("*"))

    def test_a_delete_is_tried_again(self):
        unlink, tries = Path.unlink, []

        def busy(path, *args, **kwargs):
            if path.name == self.file and len(tries) < 2:
                tries.append(None)
                raise PermissionError(13, "in use")
            unlink(path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", busy):
            self.assertIsNone(self.p.reset())
        self.assertEqual(self.audio(), ["older.wav"])

    def test_start_over_reports_a_held_file_and_the_next_start_removes_it(self):
        with hold_open({self.file}):
            self.assertEqual(self.p.reset(), str(self.dir / "audio"))
        self.assertEqual(self.p.state()["recordings"], [])
        self.assertEqual(self.audio(), ["older.wav", self.file])
        Project(self.dir)
        self.assertEqual(self.audio(), ["older.wav"])
        self.assertFalse((self.dir / "delete-later.json").exists())

    def test_the_next_start_over_removes_it(self):
        held = {self.file}
        with hold_open(held):
            self.p.reset()
            upload(self.p, "c.wav", wav())  # takes another name
            held.clear()
            self.assertIsNone(self.p.reset())
        self.assertEqual(self.audio(), ["older.wav"])

    def test_a_file_waiting_for_deletion_is_not_called_older_audio(self):
        (self.dir / "audio" / "older.wav").unlink()
        with hold_open({self.file}):
            self.p.reset()
        self.assertIsNone(self.p.kept_audio())

    def test_a_new_upload_does_not_take_a_name_that_waits_for_deletion(self):
        with hold_open({self.file}):
            self.p.reset()
        (self.dir / "audio" / self.file).unlink()  # by hand
        upload(self.p, "c.wav", wav())
        self.assertNotEqual(self.p.state()["recordings"][0]["id"], self.a)

    def test_removing_a_recording_with_a_held_file(self):
        with hold_open({self.file}):
            self.assertEqual(self.p.remove_recording(self.a), str(self.dir / "audio"))
        self.assertEqual([r["id"] for r in Project(self.dir).state()["recordings"]], [self.b])
        self.assertEqual(self.audio(), ["older.wav", f"{self.b}.wav"])

    @unittest.skipUnless(os.name == "nt", "only Windows refuses to delete an open file")
    def test_start_over_while_windows_holds_the_file_open(self):
        with open(self.dir / "audio" / self.file, "rb"):
            self.assertEqual(self.p.reset(), str(self.dir / "audio"))
        self.assertIsNone(self.p.reset())
        self.assertEqual(self.audio(), ["older.wav"])


# a copy of the app, in a process of its own, that holds the data folder until it ends
HOLD = """import sys, time
from transcribey import project
from transcribey.project import Project
p = Project(sys.argv[1])
print("ready", flush=True)
time.sleep(60)
"""


class OneCopyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "work"
        src = str(Path(project.__file__).parents[1])
        self.env = {**os.environ, "PYTHONPATH": src}

    def hold(self):
        child = subprocess.Popen(
            [sys.executable, "-c", HOLD, str(self.dir)], stdout=subprocess.PIPE, env=self.env
        )
        self.addCleanup(child.communicate)
        self.addCleanup(child.kill)
        self.assertEqual(child.stdout.readline().strip(), b"ready")
        return child

    def test_a_second_copy_does_not_start_and_says_why(self):
        self.hold()
        command = [sys.executable, "-m", "transcribey", "--data", str(self.dir)]
        second = subprocess.run(
            command + ["--port", "0", "--no-browser"],
            capture_output=True,
            text=True,
            env=self.env,
            timeout=30,
        )
        self.assertEqual(second.returncode, 1)
        self.assertIn("already using", second.stderr)
        self.assertIn("close it", second.stderr)
        self.assertIn("--data", second.stderr)

    def test_a_start_removes_what_an_interrupted_upload_left(self):
        mine = ["transcribey-upload-x.tmp.zip", "transcribey-upload-y/0.wav"]
        other = ["tmpabc.tmp", "notes.tmp.wav", "holiday/transcribey-upload-z", "audio/s1.wav"]
        for name in mine + other:
            (self.dir / name).parent.mkdir(parents=True, exist_ok=True)
            (self.dir / name).write_bytes(b"x")
        self.hold()
        self.assertEqual([n for n in mine + other if (self.dir / n).exists()], other)
        self.assertFalse((self.dir / "transcribey-upload-y").exists())

    def test_uploads_use_names_that_a_start_removes(self):
        p, seen = Project(self.dir), []

        class Source(io.BytesIO):
            def read(source, *args):
                seen.extend(f.name for f in self.dir.iterdir())
                return super().read(*args)

        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("1-a.wav", wav())
        copy = shutil.copyfileobj

        def unpack(*args):
            seen.extend(f.name for f in self.dir.iterdir())
            copy(*args)

        with mock.patch.object(shutil, "copyfileobj", unpack):
            p.add_upload(Source(z.getvalue()), len(z.getvalue()), "craig.zip")
        temps = set(seen) - {"audio", "project.json", "transcribey.lock"}
        self.assertEqual(len(temps), 2)
        self.assertTrue(all(n.startswith("transcribey-upload-") for n in temps), temps)

    def test_a_killed_copy_leaves_the_folder_free(self):
        child = self.hold()
        child.kill()
        child.wait()
        self.hold()


class SpeakersTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "work"
        self.p = Project(self.dir)

    def add(self, name="a"):
        upload(self.p, f"{name}.wav", wav())
        return self.p.state()["recordings"][-1]["id"]

    def split(self, rid):
        self.p.update_recording(rid, split=True)
        return rid

    def run_split(self, rid, turns, *lines):
        segments = [{**seg(a, text), "end": b, "who": who} for a, b, text, who in lines]
        self.p.replace_lines(rid, segments, run={"model": "m"}, turns=turns)

    def names(self):
        return [s["name"] for s in self.p.state()["speakers"]]

    def who(self):
        st = self.p.state()
        names = {s["id"]: s["name"] for s in st["speakers"]}
        return {ln["text"]: names[ln["spk"]] for ln in st["lines"]}

    def name_of(self, pid):
        return next(s["name"] for s in self.p.state()["speakers"] if s["id"] == pid)

    def pid(self, name):
        return next(s["id"] for s in self.p.state()["speakers"] if s["name"] == name)

    def test_after_split_is_turned_off_added_lines_go_to_the_recordings_speaker(self):
        a = self.split(self.add("a"))
        self.run_split(a, [[0, 5, 0], [5, 10, 1]], (0, 1, "x", 0), (6, 7, "y", 1))
        self.p.update_recording(a, split=False)
        own = self.p.recording(a)["speaker"]
        self.assertEqual(self.p.add_line_at(a, 1, 2)["spk"], own)
        self.p.replace_stretch(a, 6, 7, [seg(6, "again")])
        self.assertEqual({ln["spk"] for ln in self.p.state()["lines"][-1:]}, {own})

    def test_a_new_speaker_named_after_the_recording(self):
        a, b = self.add("a"), self.add("b")
        self.p.replace_lines(a, [seg(0, "x")])
        self.p.update_recording(a, speaker="new")
        self.assertEqual((self.names(), self.who()), (["b", "a"], {"x": "a"}))
        self.p.update_recording(b, speaker=self.pid("a"))
        self.p.update_recording(a, speaker="new")
        self.assertEqual((self.names(), self.who()), (["a", "a (2)"], {"x": "a (2)"}))
        self.assertEqual(self.p.recording(a)["speaker"], self.pid("a (2)"))

    def test_a_new_speaker_in_the_same_call_that_turns_split_off(self):
        a = self.split(self.add("a"))
        self.run_split(a, [[0, 1, 0]], (0, 1, "x", 0))
        self.p.update_recording(a, split=False, speaker="new")
        self.assertEqual((self.names(), self.who()), (["a"], {"x": "a"}))
        self.split(a)
        self.p.update_recording(a, speaker="new")
        self.assertIsNone(self.p.recording(a)["speaker"])

    def test_lines_moved_to_new_in_one_call_share_one_new_speaker(self):
        a = self.add("a")
        self.p.replace_lines(a, [seg(0, "x"), seg(2, "y"), seg(4, "z")])
        x, y, z = [ln["id"] for ln in self.p.state()["lines"]]
        self.p.edit_lines([{"id": x, "spk": "new"}, {"id": y, "spk": "new"}])
        self.assertEqual(self.who(), {"x": "Speaker 1", "y": "Speaker 1", "z": "a"})
        self.p.edit_lines([{"id": z, "spk": "new"}])
        self.assertEqual(self.who()["z"], "Speaker 2")
        self.assertTrue(self.p.state()["recordings"][0]["touched"])
        self.p.edit_lines([{"id": "nope", "spk": "new"}])
        self.assertEqual(self.names(), ["a", "Speaker 1", "Speaker 2"])

    def test_renaming_a_recording_never_makes_two_speakers_of_one_name(self):
        self.add("a")
        b = self.add("b")
        self.p.update_recording(b, name="a")
        self.assertEqual((self.p.recording(b)["name"], self.names()), ("a", ["a", "a (2)"]))

    def test_start_over_removes_audio_left_by_an_interrupted_split(self):
        self.add("a")
        folder = self.dir / "diarizer"
        folder.mkdir()
        for name in ("split-left.wav", "other.wav", "model.onnx"):
            (folder / name).write_bytes(b"x")
        self.p.reset()
        self.assertEqual(sorted(f.name for f in folder.iterdir()), ["model.onnx", "other.wav"])

    def test_a_re_run_keeps_names_when_cluster_numbers_swap(self):
        a = self.split(self.add("a"))
        self.run_split(a, [[0, 5, 0], [5, 10, 1]], (0, 5, "x", 0), (5, 10, "y", 1))
        self.p.rename_speaker(self.pid("Speaker 1"), "Alex")
        self.p.rename_speaker(self.pid("Speaker 2"), "Billie")
        self.run_split(a, [[0, 5.2, 1], [5.2, 10, 0]], (0, 5, "x", 1), (5, 10, "y", 0))
        self.assertEqual(self.who(), {"x": "Alex", "y": "Billie"})

    def random_operation(self, rng):
        st = self.p.state()

        def pick(key, *extra):
            return rng.choice([x["id"] for x in st[key]] + ["nope", *extra])

        rid, lines = pick("recordings"), [seg(0, "x"), seg(2, "y")]
        rng.choice(
            [
                lambda: self.add() if len(st["recordings"]) < 5 else None,
                lambda: self.p.update_recording(rid, split=rng.random() < 0.5),
                lambda: self.p.update_recording(rid, speaker=pick("speakers", "new")),
                lambda: self.p.merge_speakers(pick("speakers"), pick("speakers")),
                lambda: self.p.edit_lines([{"id": pick("lines"), "spk": pick("speakers", "new")}]),
                lambda: self.p.delete_line(pick("lines")),
                lambda: self.p.add_line_at(rid, 1, 2),
                lambda: self.p.replace_lines(rid, [{**lines[0], "who": 0}], turns=[[0, 1, 0]]),
                lambda: self.p.replace_lines(rid, lines),
                lambda: self.p.replace_stretch(rid, 0, 9, lines),
                lambda: self.p.remove_recording(rid) if rng.random() < 0.3 else None,
            ]
        )()

    def test_random_operations_keep_every_reference_valid(self):
        rng = random.Random(0)
        for step in range(400):
            self.random_operation(rng)
            now = self.p.state()
            recordings = {r["id"] for r in now["recordings"]}
            who = {s["id"] for s in now["speakers"]}
            used = {ln["spk"] for ln in now["lines"]} | {r["speaker"] for r in now["recordings"]}
            self.assertTrue(
                all(ln["rec"] in recordings and ln["spk"] in who for ln in now["lines"]), step
            )
            self.assertTrue(all(r["split"] or r["speaker"] in who for r in now["recordings"]), step)
            self.assertLessEqual(who, used, step)

    def two_split(self):
        a = self.split(self.add("a"))
        self.run_split(a, [[0, 4, 0], [10, 14, 1]], (0, 4, "x", 0), (10, 14, "y", 1))
        return a

    def line_id(self, text):
        return next(ln["id"] for ln in self.p.state()["lines"] if ln["text"] == text)

    def test_a_moved_line_corrects_the_turns_under_it(self):
        a = self.split(self.add("a"))
        self.run_split(a, [[0, 10, 0], [10, 14, 1]], (3, 5, "x", 0), (10, 14, "y", 1))
        one, two = self.pid("Speaker 1"), self.pid("Speaker 2")
        self.p.edit_lines([{"id": self.line_id("x"), "spk": two}])
        self.assertEqual(
            self.p.turns(a), [[0, 3, one], [3.0, 5.0, two], [5.0, 10, one], [10, 14, two]]
        )

    def test_a_part_run_again_keeps_a_line_moved_by_hand(self):
        a = self.two_split()
        self.p.edit_lines([{"id": self.line_id("x"), "spk": "new"}])
        moved = self.p.state()["lines"][0]["spk"]
        self.p.replace_stretch(a, 0, 4, [{**seg(0, "again"), "who": self.p.turns(a)[0][2]}])
        self.assertEqual(self.p.state()["lines"][0]["spk"], moved)

    def test_moving_a_line_of_a_recording_without_turns_stores_none(self):
        a = self.add("a")
        self.p.replace_lines(a, [seg(0, "x")])
        self.p.edit_lines([{"id": self.line_id("x"), "spk": "new"}])
        self.assertNotIn("turns", self.p.recording(a))

    def test_a_dropped_speakers_turns_go_to_one_new_speaker(self):
        a = self.two_split()
        two = self.pid("Speaker 2")
        self.p.delete_line(self.line_id("x"))
        first = self.p.add_line_at(a, 0, 2)["spk"]
        second = self.p.add_line_at(a, 2, 4)["spk"]
        self.assertEqual((first == second, first == two), (True, False))
        self.assertEqual([t[2] for t in self.p.turns(a)], [first, two])

    def test_a_part_run_over_a_dropped_speakers_turns_makes_one_new_speaker(self):
        a = self.two_split()
        dead = self.p.turns(a)[0][2]
        self.p.delete_line(self.line_id("x"))
        self.assertEqual(self.p.turns(a)[0][2], dead)
        parts = [{**seg(0, "p"), "who": dead}, {**seg(2, "q"), "who": dead}]
        self.p.replace_stretch(a, 0, 4, parts)
        self.assertEqual(self.who(), {"p": "Speaker 1", "q": "Speaker 1", "y": "Speaker 2"})
        self.assertNotIn(dead, [t[2] for t in self.p.turns(a)])

    def test_a_leftover_that_cannot_be_deleted_does_not_stop_start_over(self):
        self.add("a")
        (self.dir / "diarizer" / "split-stuck.wav").mkdir(parents=True)
        (self.dir / "diarizer" / "split-left.wav").write_bytes(b"x")
        self.p.reset()
        self.assertEqual([f.name for f in (self.dir / "diarizer").iterdir()], ["split-stuck.wav"])
        self.assertEqual(self.p.state()["recordings"], [])

    def test_renaming_a_recording_leaves_a_speaker_who_also_talks_elsewhere(self):
        a, b = self.add("a"), self.add("b")
        self.p.replace_lines(b, [seg(0, "x")])
        self.p.edit_lines([{"id": self.line_id("x"), "spk": self.pid("a")}])
        self.p.update_recording(a, name="Call")
        self.assertEqual((self.p.recording(a)["name"], self.who()), ("Call", {"x": "a"}))

    def test_a_re_run_reuses_the_number_of_a_speaker_it_drops(self):
        a = self.split(self.add("a"))
        self.run_split(a, [[0, 1, 0], [2, 3, 1]], (0, 1, "x", 0), (2, 3, "y", 1))
        self.run_split(a, [[2, 3, 5], [10, 11, 6]], (2, 3, "y", 5), (10, 11, "z", 6))
        self.assertEqual(self.who(), {"y": "Speaker 2", "z": "Speaker 1"})

    def test_old_project_is_migrated_and_backed_up_once(self):
        self.dir.mkdir(exist_ok=True)
        old = {
            "speakers": [
                {
                    "id": "s1",
                    "name": "Sam",
                    "file": "s1.wav",
                    "ext": ".wav",
                    "duration": 4.0,
                    "source": "1-Sam.wav",
                    "run": {"model": "m"},
                    "speech": [[0, 9]],
                    "dismissed": [[3, 9]],
                }
            ],
            "lines": [
                {
                    "id": "l2",
                    "spk": "s1",
                    "start": 0,
                    "end": 1,
                    "text": "hi",
                    "orig": "hi",
                    "conf": None,
                    "ok": True,
                }
            ],
            "seq": 2,
        }
        saved = json.dumps(old)
        (self.dir / "project.json").write_text(saved)
        p = Project(self.dir)
        self.assertFalse((self.dir / "project.v1.json").exists())
        st = p.state()
        rec, sp = st["recordings"][0], st["speakers"][0]
        self.assertEqual(sp, {"id": "p3", "name": "Sam"})
        self.assertEqual(
            (rec["id"], rec["name"], rec["split"], rec["speaker"], rec["run"], rec["speech"]),
            ("s1", "Sam", False, "p3", {"model": "m"}, [[0, 9]]),
        )
        self.assertEqual((rec["dismissed"], rec["duration"]), ([[3, 9]], 4.0))
        self.assertEqual((st["lines"][0]["rec"], st["lines"][0]["spk"]), ("s1", "p3"))
        p.rename_speaker("p3", "Samuel")
        self.assertEqual((self.dir / "project.v1.json").read_text(), saved)
        again = Project(self.dir)
        again.rename_speaker("p3", "Sammy")
        self.assertEqual((self.dir / "project.v1.json").read_text(), saved)
        self.assertEqual(again.state()["speakers"], [{"id": "p3", "name": "Sammy"}])

    def test_an_existing_backup_is_not_overwritten(self):
        self.dir.mkdir(exist_ok=True)
        (self.dir / "project.v1.json").write_text("keep")
        (self.dir / "project.json").write_text(json.dumps({"speakers": [], "lines": [], "seq": 0}))
        Project(self.dir).set_speech("nope", [])
        upload(Project(self.dir), "a.wav", wav())
        self.assertEqual((self.dir / "project.v1.json").read_text(), "keep")

    def test_one_speaker_for_two_recordings_and_pruning(self):
        a, b = self.add("a"), self.add("b")
        self.p.replace_lines(a, [seg(0, "one")])
        self.p.replace_lines(b, [seg(2, "two")])
        self.p.update_recording(b, speaker=self.pid("a"))
        self.assertEqual(self.names(), ["a"])
        self.assertEqual(self.who(), {"one": "a", "two": "a"})
        self.p.update_recording(b, speaker="nope")
        self.assertEqual(self.p.recording(b)["speaker"], self.pid("a"))
        self.p.update_recording(a, name="renamed")
        self.assertEqual(self.names(), ["a"])
        self.p.remove_recording(a)
        self.assertEqual(self.names(), ["a"])
        self.p.remove_recording(b)
        self.assertEqual(self.names(), [])

    def test_renaming_a_recording_renames_only_its_own_same_named_speaker(self):
        a = self.add("a")
        self.p.update_recording(a, name=" Call ")
        self.assertEqual((self.p.recording(a)["name"], self.names()), ("Call", ["Call"]))
        self.p.rename_speaker(self.pid("Call"), "Alex")
        self.p.update_recording(a, name="Other")
        self.assertEqual(self.names(), ["Alex"])
        self.p.update_recording(a, name="  ")
        self.assertEqual(self.p.recording(a)["name"], "Other")

    def test_split_on_and_off_without_a_run_gives_the_same_speaker_back(self):
        a = self.add("a")
        self.p.replace_lines(a, [seg(0, "one")])
        before = self.p.recording(a)["speaker"]
        self.p.update_recording(a, split=True)
        self.assertIsNone(self.p.recording(a)["speaker"])
        self.assertEqual(self.who(), {"one": "a"})
        self.p.update_recording(a, split=False)
        self.assertEqual(self.p.recording(a)["speaker"], before)
        self.assertEqual((self.names(), self.who()), (["a"], {"one": "a"}))

    def test_unsplit_after_several_speakers_makes_one_with_a_unique_name(self):
        a = self.split(self.add("a"))
        self.run_split(a, [[0, 1, 0], [2, 3, 1]], (0, 1, "x", 0), (2, 3, "y", 1))
        self.p.rename_speaker(self.pid("Speaker 1"), "a")
        self.p.update_recording(a, split=False)
        self.assertEqual(self.name_of(self.p.recording(a)["speaker"]), "a (2)")
        self.assertEqual(self.names(), ["a", "Speaker 2", "a (2)"])
        self.assertEqual(self.who(), {"x": "a", "y": "Speaker 2"})

    def test_unsplit_of_a_recording_that_is_not_split_does_nothing(self):
        a = self.add("a")
        self.p.replace_lines(a, [seg(0, "one")])
        before = self.p.state()
        self.p.update_recording(a, split=False)
        self.assertEqual(self.p.state(), before)

    def test_speaker_numbers_are_unused_in_the_whole_project(self):
        a, b = self.split(self.add("a")), self.split(self.add("b"))
        self.run_split(a, [[0, 2, 1], [3, 4, 0]], (0, 2, "x", 1), (3, 4, "y", 0))
        self.assertEqual(self.who(), {"x": "Speaker 1", "y": "Speaker 2"})
        self.run_split(b, [[0, 2, 0]], (0, 2, "z", 0))
        self.assertEqual(self.who()["z"], "Speaker 3")
        self.assertEqual(self.names(), ["Speaker 1", "Speaker 2", "Speaker 3"])
        self.assertNotIn("turns", self.p.state()["recordings"][0])
        self.assertEqual(
            self.p.turns(a), [[0, 2, self.pid("Speaker 1")], [3, 4, self.pid("Speaker 2")]]
        )

    def test_typed_names_survive_a_re_run(self):
        a = self.split(self.add("a"))
        self.run_split(a, [[0, 10, 0], [11, 14, 1]], (0, 10, "x", 0), (11, 14, "y", 1))
        self.p.rename_speaker(self.pid("Speaker 1"), "Alex")
        self.p.rename_speaker(self.pid("Speaker 2"), "Billie")
        ids = [self.pid("Alex"), self.pid("Billie")]
        self.run_split(
            a,
            [[11, 14, 0], [0, 10, 1], [20, 22, 2]],
            (0, 10, "x", 1),
            (11, 14, "y", 0),
            (20, 22, "z", 2),
        )
        self.assertEqual(self.who(), {"x": "Alex", "y": "Billie", "z": "Speaker 1"})
        self.assertEqual([self.pid("Alex"), self.pid("Billie")], ids)

    def test_a_first_split_run_does_not_reuse_the_one_person_speaker(self):
        a = self.add("a")
        self.p.replace_lines(a, [seg(0, "x")])
        self.split(a)
        self.run_split(a, [[0, 1, 0]], (0, 1, "x", 0))
        self.assertEqual(self.names(), ["Speaker 1"])

    def test_split_run_without_turns_is_one_speaker(self):
        a = self.split(self.add("a"))
        self.p.replace_lines(a, [seg(0, "x"), seg(5, "y")], turns=[])
        self.assertEqual(self.who(), {"x": "Speaker 1", "y": "Speaker 1"})
        self.p.replace_lines(a, [seg(0, "x")], turns=[])
        self.assertEqual(self.names(), ["Speaker 1"])

    def test_a_finished_run_that_is_not_split_drops_the_turns(self):
        a = self.split(self.add("a"))
        self.run_split(a, [[0, 1, 0]], (0, 1, "x", 0))
        self.p.update_recording(a, split=False)
        self.assertTrue(self.p.recording(a)["turns"])
        self.assertEqual(self.p.turns(a), [])
        self.p.replace_lines(a, [seg(0, "x")])
        self.assertEqual((self.p.turns(a), self.names()), ([], ["Speaker 1"]))

    def test_merge_moves_lines_recordings_and_turns(self):
        a, b = self.split(self.add("a")), self.add("b")
        self.run_split(a, [[0, 1, 0], [2, 3, 1]], (0, 1, "x", 0), (2, 3, "y", 1))
        self.p.replace_lines(b, [seg(5, "z")])
        one, two, own = self.pid("Speaker 1"), self.pid("Speaker 2"), self.pid("b")
        self.p.merge_speakers(own, one)
        self.p.merge_speakers(two, one)
        self.p.merge_speakers(one, one)
        self.p.merge_speakers("nope", one)
        self.p.merge_speakers(one, "nope")
        self.assertEqual(self.names(), ["Speaker 1"])
        self.assertEqual(self.who(), {"x": "Speaker 1", "y": "Speaker 1", "z": "Speaker 1"})
        self.assertEqual(self.p.recording(b)["speaker"], one)
        self.assertEqual([t[2] for t in self.p.turns(a)], [one, one])

    def touched(self):
        recordings = self.p.state()["recordings"]
        self.assertFalse(any("moved_by_hand" in r for r in recordings))
        return [r["touched"] for r in recordings]

    def test_moving_a_line_by_hand_touches_until_the_next_full_run(self):
        a = self.split(self.add("a"))
        turns, lines = [[0, 1, 0], [2, 3, 1]], [(0, 1, "x", 0), (2, 3, "y", 1)]
        self.run_split(a, turns, *lines)
        x = self.p.state()["lines"][0]["id"]
        self.p.edit_lines([{"id": x, "spk": self.pid("Speaker 1")}])
        self.assertEqual(self.touched(), [False])
        self.p.edit_lines([{"id": x, "spk": self.pid("Speaker 2")}])
        self.assertEqual(self.touched(), [True])
        self.p.replace_stretch(a, 2, 3, [])
        self.assertEqual(self.touched(), [True])
        self.run_split(a, turns, *lines)
        self.assertEqual(self.touched(), [False])

    def test_merging_touches_only_recordings_with_turns_whose_lines_moved(self):
        a, b, c = self.split(self.add("a")), self.add("b"), self.add("c")
        self.run_split(a, [[0, 1, 0]], (0, 1, "x", 0))
        self.p.replace_lines(b, [seg(2, "y")])
        self.p.replace_lines(c, [seg(4, "z")])
        self.p.merge_speakers(self.pid("b"), self.pid("c"))
        self.assertEqual(self.touched(), [False, False, False])
        self.p.merge_speakers(self.pid("c"), self.pid("Speaker 1"))
        self.assertEqual(self.touched(), [False, False, False])
        self.p.merge_speakers(self.pid("Speaker 1"), self.split_speaker_of(b))
        self.assertEqual(self.touched(), [True, False, False])

    def split_speaker_of(self, rid):
        self.p.update_recording(rid, split=True)
        self.p.replace_lines(rid, [{**seg(2, "y"), "who": 0}], turns=[[2, 3, 0]])
        return self.p.state()["lines"][1]["spk"]

    def test_assigning_a_recording_to_a_speaker_does_not_touch_it(self):
        a, b = self.add("a"), self.add("b")
        self.p.replace_lines(a, [seg(0, "x")])
        self.p.replace_lines(b, [seg(2, "y")])
        self.p.update_recording(b, speaker=self.pid("a"))
        self.assertEqual(self.touched(), [False, False])

    def test_reset_also_forgets_the_backup_of_an_old_project(self):
        self.dir.mkdir(exist_ok=True)
        (self.dir / "project.json").write_text(json.dumps({"speakers": [], "lines": [], "seq": 0}))
        p = Project(self.dir)
        upload(p, "a.wav", wav())
        self.assertTrue((self.dir / "project.v1.json").exists())
        p.reset()
        self.assertFalse((self.dir / "project.v1.json").exists())

    def test_a_line_moves_to_another_speaker_and_the_emptied_one_is_dropped(self):
        a = self.split(self.add("a"))
        self.run_split(a, [[0, 1, 0], [2, 3, 1]], (0, 1, "x", 0), (2, 3, "y", 1))
        line = self.p.state()["lines"][1]["id"]
        self.p.edit_lines([{"id": line, "spk": "nope"}])
        self.assertEqual(self.names(), ["Speaker 1", "Speaker 2"])
        self.p.edit_lines([{"id": line, "spk": self.pid("Speaker 1")}])
        self.assertEqual(self.names(), ["Speaker 1"])
        self.assertIn("Speaker 1: y", self.p.export("txt")[0])

    def test_deleting_the_last_line_of_a_speaker_drops_them(self):
        a = self.split(self.add("a"))
        self.run_split(a, [[0, 1, 0], [2, 3, 1]], (0, 1, "x", 0), (2, 3, "y", 1))
        self.p.delete_line(self.p.state()["lines"][1]["id"])
        self.assertEqual(self.names(), ["Speaker 1"])
        self.assertIn("run", self.p.recording(a))
        self.assertEqual(len(self.p.turns(a)), 2)

    def test_added_lines_take_the_speaker_from_turns_or_the_nearest_line(self):
        a = self.split(self.add("a"))
        self.run_split(a, [[0, 5, 0], [6, 20, 1]], (0, 1, "x", 0), (6, 7, "y", 1))
        one, two = self.pid("Speaker 1"), self.pid("Speaker 2")
        self.assertEqual(self.p.add_line_at(a, 2, 4)["spk"], one)
        self.assertEqual(self.p.add_line_at(a, 4, 12)["spk"], two)
        self.assertEqual(self.p.add_line_at(a, 30, 31)["spk"], two)
        b = self.add("b")
        self.p.replace_lines(b, [seg(0, "early"), seg(50, "late")])
        self.p.edit_lines([{"id": self.p.state()["lines"][-1]["id"], "spk": one}])
        self.split(b)
        self.assertEqual(self.p.add_line_at(b, 40, 45)["spk"], one)
        c = self.split(self.add("c"))
        self.assertEqual(self.name_of(self.p.add_line_at(c, 0, 1)["spk"]), "Speaker 3")

    def test_stretch_uses_the_segments_speakers(self):
        a = self.split(self.add("a"))
        self.run_split(a, [[0, 5, 0], [6, 9, 1]], (0, 1, "x", 0), (6, 7, "y", 1))
        two = self.pid("Speaker 2")
        self.p.replace_stretch(a, 5, 9, [{**seg(6, "new"), "who": two}])
        self.assertEqual(self.who(), {"x": "Speaker 1", "new": "Speaker 2"})

    def test_missed_speech_and_run_are_per_recording(self):
        a = self.split(self.add("a"))
        segments = [{**seg(0, "x"), "who": 0}, {**seg(5, "y"), "who": 1}]
        self.p.replace_lines(a, segments, speech=[[0, 10]], turns=[[0, 1, 0], [5, 6, 1]])
        self.assertEqual(
            self.p.state()["recordings"][0]["missed"],
            [{"start": 1, "end": 5}, {"start": 6, "end": 10}],
        )


if __name__ == "__main__":
    unittest.main()
