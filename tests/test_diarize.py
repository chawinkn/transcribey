import http.client
import io
import json
import os
import shlex
import signal
import sys
import tarfile
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import av
from helpers import wav

from transcribey import diarize, install_diarizer

SCRIPT = """#!{python}
import sys, time, wave
{body}
"""


class CommandTest(unittest.TestCase):
    def test_the_install_command_names_the_data_folder_quoted(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp).resolve() / "my work"
            got = diarize.install_command(data)
        prefix = "python -m transcribey.install_diarizer --data "
        self.assertTrue(got.startswith(prefix), got)
        quoted = got[len(prefix) :]
        if os.name == "nt":
            self.assertEqual(quoted, f'"{data}"')
        else:
            self.assertEqual(shlex.split(quoted), [str(data)])


class WindowsPathTest(unittest.TestCase):
    def test_quoting_for_a_windows_shell(self):
        for path, want in (
            (r"C:\Users\sam\work_1.0-a", r"C:\Users\sam\work_1.0-a"),
            (r"C:\my work", r'"C:\my work"'),
            (r"C:\R&D\work", r'"C:\R&D\work"'),
            (r"C:\(old)\work", r'"C:\(old)\work"'),
            (r"C:\a$b", "<your data folder>"),
            ("C:\\a`b", "<your data folder>"),
            (r"C:\%TEMP%", "<your data folder>"),
            ('C:\\a"b', "<your data folder>"),
            ("C:\\a\u201cb", "<your data folder>"),
        ):
            self.assertEqual(diarize.windows_quote(path), want, path)


class ParseTest(unittest.TestCase):
    def test_turn_lines_are_read_and_the_rest_ignored(self):
        output = "\n".join(
            [
                "/x/parse-options.cc:Read:379 tool --model=1.0 -- 2.0",
                "",
                "31.390 -- 35.400 speaker_01",
                "1.420 -- 3.010 speaker_00\r",
                "Elapsed seconds: 2.0",
            ]
        )
        self.assertEqual(diarize.parse_turns(output), [[1.42, 3.01, 0], [31.39, 35.4, 1]])

    def test_state_is_unsupported_on_an_unknown_platform(self):
        with mock.patch.object(diarize, "PLATFORMS", {}):
            self.assertEqual(diarize.diarizer_state("nowhere"), "unsupported")


@unittest.skipUnless(os.name == "posix" and diarize.platform_name(), "needs a script as the tool")
class TurnsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.audio = self.data / "a.wav"
        self.audio.write_bytes(wav())

    def tool(self, body):
        path = diarize.tool_path(self.data)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(SCRIPT.format(python=sys.executable, body=body))
        path.chmod(0o755)
        (diarize.diarizer_dir(self.data) / "model.onnx").write_bytes(b"")

    def left_over(self):
        return list(diarize.diarizer_dir(self.data).glob("*.wav"))

    def test_turns_from_both_streams_of_a_16k_mono_wav(self):
        self.tool('print("2.0 -- 3.0 speaker_01")\nprint("0.5 -- 2.5 speaker_00", file=sys.stderr)')
        self.assertEqual(diarize.diarizer_state(self.data), "installed")
        got = diarize.turns(self.audio, self.data, lambda: False)
        self.assertEqual(got, [[0.5, 2.5, 0], [2.0, 3.0, 1]])
        self.assertEqual(self.left_over(), [])

    def test_the_wav_format_and_arguments(self):
        self.tool(
            "import json\n"
            "with wave.open(sys.argv[-1]) as w:\n"
            "    got = [w.getframerate(), w.getnchannels(), w.getsampwidth(), sys.argv[1:-1]]\n"
            'open(sys.argv[0] + ".json", "w").write(json.dumps(got))'
        )
        self.assertEqual(diarize.turns(self.audio, self.data, lambda: False), [])
        rate, channels, width, args = json.loads(
            Path(str(diarize.tool_path(self.data)) + ".json").read_text()
        )
        self.assertEqual((rate, channels, width), (16000, 1, 2))
        self.assertEqual(args[0], "--model=model.onnx")
        self.assertIn("--chunk-size-ms=27200", args)

    def test_the_audio_copy_is_named_so_leftovers_can_be_found(self):
        self.tool('open(sys.argv[0] + ".name", "w").write(sys.argv[-1])')
        diarize.turns(self.audio, self.data, lambda: False)
        used = Path(Path(str(diarize.tool_path(self.data)) + ".name").read_text())
        self.assertEqual(str(used), used.name)
        self.assertRegex(used.name, r"^split-.*\.wav$")

    def test_a_relative_data_folder_works_and_the_tool_runs_inside_it(self):
        self.tool(
            "import os\n"
            'assert os.path.isfile("model.onnx") and os.path.isfile(sys.argv[-1])\n'
            'print("0.5 -- 1.5 speaker_00")'
        )
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(self.data.parent)
        got = diarize.turns(self.audio, self.data.name, lambda: False)
        self.assertEqual(got, [[0.5, 1.5, 0]])

    def test_a_file_without_an_audio_stream_says_so(self):
        self.tool("")
        video = self.data / "v.mp4"
        with av.open(str(video), "w") as out:
            stream = out.add_stream("mpeg4", rate=1)
            stream.width, stream.height, stream.pix_fmt = 16, 16, "yuv420p"
            frame = av.VideoFrame(16, 16, "yuv420p")
            for packet in [*stream.encode(frame), *stream.encode(None)]:
                out.mux(packet)
        with self.assertRaisesRegex(RuntimeError, "no audio could be read from this file"):
            diarize.turns(video, self.data, lambda: False)
        self.assertEqual(self.left_over(), [])

    def test_failure_raises_with_the_last_useful_line(self):
        self.tool('print("bad model file", file=sys.stderr)\nsys.exit(3)')
        with self.assertRaisesRegex(RuntimeError, "exit code 3.*bad model file"):
            diarize.turns(self.audio, self.data, lambda: False)
        self.assertEqual(self.left_over(), [])

    def test_cancel_kills_the_tool_even_with_a_full_pipe(self):
        self.tool('print("x" * 1000000, flush=True)\ntime.sleep(60)')
        start = time.time()
        got = diarize.turns(self.audio, self.data, lambda: time.time() - start > 1)
        self.assertIsNone(got)
        self.assertLess(time.time() - start, 20)
        self.assertEqual(self.left_over(), [])


def archive(path, files, links=()):
    with tarfile.open(path, "w:bz2") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name, target in links:
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    return path


class InstallTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "data"
        self.tool = archive(
            self.root / "tool.tar.bz2",
            {
                f"pkg/bin/{diarize.TOOL}": b"tool",
                "pkg/bin/sherpa-onnx": b"other tool",
                "pkg/lib/libonnxruntime.so.1": b"library",
                "pkg/lib/libother.so": b"no",
                "../escape": b"no",
            },
            [("pkg/lib/libonnxruntime.so", "libonnxruntime.so.1")],
        )
        self.model = archive(
            self.root / "model.tar.bz2",
            {"m/nemotron-3-diarization.onnx": b"model", "m/README.md": b"no"},
        )

    def install(self, sha=None):
        def download(url, dest):
            source = self.tool if "nightly" in url else self.model
            Path(dest).write_bytes(source.read_bytes())

        sha = sha or install_diarizer.hashlib.sha256(self.model.read_bytes()).hexdigest()
        with (
            mock.patch.object(install_diarizer, "download", download),
            mock.patch.object(install_diarizer, "MODEL_SHA256", sha),
            redirect_stdout(io.StringIO()),
        ):
            return install_diarizer.install(self.data, "linux-x64")

    def files(self):
        return sorted(
            p.relative_to(self.data).as_posix() for p in self.data.rglob("*") if p.is_file()
        )

    def test_only_the_needed_members_are_installed(self):
        with mock.patch.object(diarize.platform, "system", return_value="Linux"):
            final = self.install()
        self.assertEqual(
            self.files(),
            [
                f"diarizer/bin/{diarize.TOOL}",
                "diarizer/lib/libonnxruntime.so",
                "diarizer/lib/libonnxruntime.so.1",
                "diarizer/model.onnx",
            ],
        )
        link = final / "lib" / "libonnxruntime.so"
        self.assertEqual((link.read_bytes(), link.is_symlink()), (b"library", False))
        self.assertEqual((final / "model.onnx").read_bytes(), b"model")
        if os.name == "posix":
            self.assertTrue(os.access(final / "bin" / diarize.TOOL, os.X_OK))
        self.assertFalse((self.root / "escape").exists())
        self.install()
        self.assertEqual(len(self.files()), 4)

    def test_hash_mismatch_installs_nothing_and_keeps_an_earlier_install(self):
        with self.assertRaisesRegex(OSError, "checksum"):
            self.install(sha="0" * 64)
        self.assertEqual(list(self.data.iterdir()), [])
        self.install()
        before = self.files()
        with self.assertRaisesRegex(OSError, "checksum"):
            self.install(sha="0" * 64)
        self.assertEqual(self.files(), before)

    def test_an_archive_without_the_tool_is_refused(self):
        archive(self.tool, {"pkg/lib/libonnxruntime.so": b"library"})
        with self.assertRaisesRegex(OSError, "does not hold"):
            self.install()
        self.assertEqual(list(self.data.iterdir()), [])

    def refused(self):
        downloaded = []
        with mock.patch.object(install_diarizer, "download", lambda *a: downloaded.append(a)):
            with self.assertRaisesRegex(OSError, "not a speaker-splitting install. Move it first"):
                install_diarizer.install(self.data, "linux-x64")
        self.assertEqual(downloaded, [])

    def test_a_folder_of_something_else_is_left_alone(self):
        (self.data / "diarizer").mkdir(parents=True)
        (self.data / "diarizer" / "notes.txt").write_text("mine")
        self.refused()
        self.assertEqual(self.files(), ["diarizer/notes.txt"])

    def test_a_file_in_the_folders_place_is_left_alone(self):
        self.data.mkdir()
        (self.data / "diarizer").write_text("mine")
        self.refused()
        self.assertEqual((self.data / "diarizer").read_text(), "mine")

    @unittest.skipUnless(os.name == "posix", "needs a symlink")
    def test_a_link_in_the_folders_place_is_left_alone(self):
        self.data.mkdir()
        (self.root / "elsewhere").mkdir()
        (self.data / "diarizer").symlink_to(self.root / "elsewhere")
        self.refused()
        self.assertTrue((self.data / "diarizer").is_symlink())

    def test_an_empty_folder_is_installed_into(self):
        (self.data / "diarizer").mkdir(parents=True)
        self.install()
        self.assertIn("diarizer/model.onnx", self.files())

    def run_main(self, download):
        before = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, before)
        with (
            mock.patch.object(install_diarizer, "download", download),
            mock.patch.object(diarize, "platform_name", return_value="linux-x64"),
            mock.patch.object(sys, "argv", ["x", "--data", str(self.data)]),
            redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit) as stopped,
        ):
            install_diarizer.main()
        return str(stopped.exception)

    def test_cut_downloads_and_truncated_archives_end_with_a_message(self):
        for error in (http.client.IncompleteRead(b""), EOFError("ended early")):

            def download(url, dest, error=error):
                raise error

            self.assertIn("Could not install speaker splitting", self.run_main(download))
            self.assertEqual(list(self.data.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "needs SIGTERM")
    def test_sigterm_during_an_install_cleans_the_temporary_folder(self):
        def download(url, dest):
            Path(dest).write_bytes(b"part")
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)

        self.assertIn("not installed", self.run_main(download))
        self.assertEqual(list(self.data.iterdir()), [])

    def test_only_https_is_downloaded(self):
        with self.assertRaisesRegex(OSError, "without https"):
            install_diarizer.download("http://example.invalid/x", self.root / "x")


if __name__ == "__main__":
    unittest.main()
