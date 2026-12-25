import hashlib
import io
import os
import shutil
import sys
import threading
import unittest
import zipfile
from collections import namedtuple
from pathlib import Path
from unittest import mock

from helpers import FakeEngine, upload, wav
from test_installs import Base, patch

from transcribey import installs, nvidia, server, transcribe

DLLS = {"cublas64_12.dll": b"b" * 3000, "cublasLt64_12.dll": b"l" * 4000, "License.txt": b"terms"}


def smi(rows, old=False):
    """A fake nvidia-smi: one (driver, MiB, compute capability) per card."""

    def query(fields):
        if "compute_cap" in fields:
            return [] if old else [list(row) for row in rows]
        return [list(row[:2]) for row in rows]

    return query


class Fake(unittest.TestCase):
    def use(self, query, system=("Windows", "AMD64")):
        patch(self, nvidia, "_query", query)
        patch(self, nvidia.platform, "system", lambda: system[0])
        patch(self, nvidia.platform, "machine", lambda: system[1])
        nvidia.forget()
        self.addCleanup(nvidia.forget)


class CardTest(Fake):
    def card(self, rows, old=False):
        self.use(smi(rows, old))
        return nvidia.card()

    def test_which_cards_and_drivers_count(self):
        self.assertEqual(self.card([("617.42", "6144", "8.6")]), "ok")
        self.assertEqual(self.card([("528.33", "2048", "7.5")]), "ok")
        self.assertEqual(self.card([("528.32", "6144", "8.6")]), "driver")
        self.assertEqual(self.card([("391.35", "6144", "7.5")], old=True), "driver")
        self.assertIsNone(self.card([("617.42", "1024", "8.6")]), "too little memory")
        self.assertIsNone(self.card([("617.42", "4096", "6.1")]), "no float16")
        self.assertIsNone(self.card([("617.42", "[N/A]", "[N/A]")]))
        self.assertIsNone(self.card([]))
        both = [("617.42", "1024", "5.0"), ("617.42", "8192", "12.0")]
        self.assertEqual(self.card(both), "ok")

    def test_a_slow_answer_is_asked_once_and_again_later(self):
        asked = []
        answers = [None, [["617.42", "6144", "8.6"]]]
        self.use(lambda fields: asked.append(fields) or answers.pop(0))
        clock = [100.0]
        patch(self, nvidia.time, "monotonic", lambda: clock[0])
        self.assertIsNone(nvidia.card())
        self.assertIsNone(nvidia.card())
        self.assertEqual(len(asked), 1, "no second wait")
        clock[0] += nvidia.RETRY_SECONDS
        self.assertEqual((nvidia.card(), nvidia.card()), ("ok", "ok"))
        self.assertEqual(len(asked), 2, "an answer with a card is kept")

    def test_an_answer_without_a_card_is_not_kept(self):
        rows = []
        self.use(lambda fields: list(rows))
        self.assertIsNone(nvidia.card())
        rows.append(["617.42", "6144", "8.6"])
        self.assertEqual(nvidia.card(), "ok")

    def test_which_cards_are_too_small_for_the_large_models(self):
        for memory, small in (("2048", True), ("4096", True), ("6144", False), ("12288", False)):
            self.use(smi([("617.42", memory, "8.6")]))
            self.assertIs(nvidia.small_card(), small, memory)
        self.use(smi([("617.42", "4096", "8.6"), ("617.42", "8192", "7.5")]))
        self.assertFalse(nvidia.small_card())
        self.use(smi([]))
        self.assertFalse(nvidia.small_card())
        self.use(smi([("617.42", "4096", "8.6")]), ("Linux", "x86_64"))
        self.assertFalse(nvidia.small_card())

    def test_a_computer_without_nvidia_smi_has_no_card(self):
        with mock.patch.dict(os.environ, {"SystemRoot": "nowhere"}):
            self.assertEqual(nvidia._query("driver_version"), [])


class StateTest(Fake):
    def setUp(self):
        self.data = Path("nowhere")
        patch(self, os, "environ", {**os.environ, "PATH": ""})
        patch(self, nvidia.importlib.util, "find_spec", lambda name: None)

    def test_only_a_windows_computer_with_a_good_card_is_offered_the_files(self):
        good = smi([("617.42", "6144", "8.6")])
        self.use(good)
        self.assertEqual(nvidia.state(self.data), "missing")
        self.use(good, ("Linux", "x86_64"))
        self.assertEqual(nvidia.state(self.data), "")
        self.use(smi([]))
        self.assertEqual(nvidia.state(self.data), "")
        self.use(smi([("500.00", "6144", "8.6")]))
        self.assertEqual(nvidia.state(self.data), "driver")

    def test_a_python_installation_with_the_files_is_not_offered_them(self):
        self.use(smi([("617.42", "6144", "8.6")]))
        tmp = Path(__file__).parent / "nowhere"
        os.environ["PATH"] = str(tmp)
        with mock.patch.object(Path, "is_file", lambda p: p == tmp / "cublas64_12.dll"):
            self.assertEqual(nvidia.state(self.data), "")
            # the packaged app never counts what is on the PATH
            with mock.patch.object(sys, "frozen", True, create=True):
                self.assertEqual(nvidia.state(self.data), "missing")


class FilesTest(Base, Fake):
    def setUp(self):
        super().setUp()
        package = io.BytesIO()
        files = {n: (f"pkg/{n}", len(d)) for n, d in DLLS.items()}
        with zipfile.ZipFile(package, "w") as z:
            for name, data in DLLS.items():
                z.writestr(f"pkg/{name}", data)
            z.writestr("pkg/nvblas64_12.dll", b"not needed")
        self.package = package.getvalue()
        self.server.files["/nvidia.whl"] = self.package
        for name, value in (
            ("URL", "https://huggingface.co/nvidia.whl"),
            ("SIZE", len(self.package)),
            ("SHA256", hashlib.sha256(self.package).hexdigest()),
            ("FILES", files),
            ("NEED", 10_000),
        ):
            patch(self, nvidia, name, value)
        self.use(smi([("617.42", "6144", "8.6")]))
        patch(self, nvidia, "_elsewhere", lambda: False)
        upload(self.project, "a.wav", wav())
        self.rid = self.project.state()["recordings"][0]["id"]

    def download(self):
        self.assertIsNone(self.installs.add("nvidia"))
        return self.wait("nvidia")

    def names(self):
        """What the data folder holds beside the project."""
        project = {"audio", "project.json", "s1.wav", "transcribey.lock"}
        return sorted(p.name for p in self.data.rglob("*") if p.name not in project)

    def run_job(self):
        self.assertEqual(self.job.start({"recordings": [self.rid], "model": "small"}), {"ok": True})
        self.job.wait(10)

    def test_the_download_keeps_only_the_needed_files(self):
        self.assertEqual(self.download()["phase"], "done")
        self.assertEqual(self.names(), sorted(["nvidia", *DLLS]))
        self.assertEqual(nvidia.state(self.data), "installed")
        self.assertEqual(self.installs.add("nvidia"), "Already installed")

    def test_unpacking_the_files_reports_how_far_it_is(self):
        seen = []
        real = self.installs._unpacking

        def unpacking(item, got, total):
            real(item, got, total)
            seen.append((item["phase"], got, total))

        patch(self, self.installs, "_unpacking", unpacking)
        self.download()
        total = sum(map(len, DLLS.values()))
        self.assertEqual(seen[0], ("unpacking", 0, total))
        self.assertEqual(seen[-1], ("unpacking", total, total))

    def test_a_computer_without_a_card_cannot_download(self):
        self.use(smi([]))
        self.assertIn("not for this computer", self.installs.add("nvidia"))

    def test_a_wrong_checksum_installs_nothing_and_can_be_tried_again(self):
        with mock.patch.object(nvidia, "SHA256", "0" * 64):
            item = self.download()
        self.assertEqual(item["phase"], "error")
        self.assertIn("checksum", item["error"])
        self.assertEqual(self.names(), [])
        self.assertEqual(self.download()["phase"], "done")

    def test_a_stopped_download_leaves_nothing_and_can_be_tried_again(self):
        self.gate.clear()
        self.installs.add("nvidia")
        self.wait("nvidia", ("downloading",))
        self.assertEqual(self.installs.remove("nvidia"), "Stop the download first")
        self.installs.cancel("nvidia")
        self.assertEqual(self.wait("nvidia")["phase"], "cancelled")
        self.assertEqual(self.names(), [])
        self.gate.set()
        self.assertEqual(self.download()["phase"], "done")

    def test_no_room_on_the_disk_installs_nothing(self):
        usage = namedtuple("usage", "total used free")(1, 1, 1)
        with mock.patch.object(shutil, "disk_usage", return_value=usage):
            item = self.download()
        self.assertEqual(item["phase"], "error")
        self.assertIn("free disk space", item["error"])

    def test_an_incomplete_folder_is_replaced(self):
        nvidia.folder(self.data).mkdir(parents=True)
        (nvidia.folder(self.data) / "cublas64_12.dll").write_bytes(b"half")
        self.assertEqual(nvidia.state(self.data), "missing")
        self.assertEqual(self.download()["phase"], "done")
        self.assertTrue(nvidia.installed(self.data))

    def test_the_files_are_deleted_after_the_engine_is_dropped(self):
        self.write()
        self.download()
        self.run_job()
        self.assertIsNotNone(self.job._engine)
        self.assertIsNone(self.installs.remove("nvidia"))
        self.assertIsNone(self.job._engine)
        self.assertEqual(nvidia.state(self.data), "missing")
        self.assertNotIn("nvidia", self.installs.status())
        self.assertEqual([p.name for p in self.data.glob(".part-*")], [])

    def test_the_files_stay_while_a_run_is_on(self):
        self.write()
        self.download()
        go = threading.Event()

        class Waiting(FakeEngine):
            def transcribe(self, *a, **kw):
                go.wait(10)
                return super().transcribe(*a, **kw)

        self.job.engine_cls = Waiting
        self.job.start({"recordings": [self.rid], "model": "small"})
        self.assertEqual(self.installs.remove("nvidia"), "Stop the transcription first")
        go.set()
        self.job.wait(10)
        self.assertTrue(nvidia.installed(self.data))

    def test_the_next_run_after_the_download_loads_a_new_engine(self):
        self.write()
        loads = []

        class Counted(FakeEngine):
            def __init__(self, *a):
                super().__init__(*a)
                loads.append(a)

        self.job.engine_cls = Counted
        self.run_job()
        self.run_job()
        self.download()
        self.run_job()
        self.assertEqual(len(loads), 2)

    def test_the_packaged_app_uses_a_card_only_with_its_own_files(self):
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertFalse(nvidia.usable())
            self.assertEqual(transcribe.cuda_count(), 0)
            self.download()
            self.assertTrue(nvidia.usable())

    def test_files_of_another_version_can_still_be_deleted(self):
        nvidia.folder(self.data).mkdir(parents=True)
        (nvidia.folder(self.data) / "cublas64_12.dll").write_bytes(b"older")
        self.use(smi([]))
        env = server.nvidia_env(self.data)
        self.assertEqual((env["state"], env["old"]), ("", True))
        self.assertIsNone(self.installs.remove("nvidia"))
        self.assertFalse(server.nvidia_env(self.data)["old"])

    def test_the_page_is_told_the_sizes(self):
        env = server.nvidia_env(self.data)
        self.assertEqual(
            (env["state"], env["size"], env["need"]),
            ("missing", len(self.package), 10_000 + installs.SPARE),
        )


class LoadTest(unittest.TestCase):
    def test_files_that_do_not_load_are_reported_to_the_page(self):
        sent = []
        conn = mock.Mock(send=sent.append)
        with (
            mock.patch.object(nvidia, "load", return_value="bad image"),
            mock.patch.object(nvidia, "use_data"),
            mock.patch.object(transcribe, "add_nvidia_dll_dirs"),
        ):
            transcribe._load_nvidia_files(None, conn)
        self.assertIn("could not be loaded (bad image)", sent[0][1]["note"])


if __name__ == "__main__":
    unittest.main()
