"""What the page shows about an NVIDIA card, read from headless Chrome. Skipped without Chrome."""

import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from helpers import FakeEngine
from test_installs import patch
from test_nvidia import Fake, smi

from transcribey import models, nvidia, server, transcribe
from transcribey.project import Project

CHROME = shutil.which("google-chrome") or shutil.which("chromium")


@unittest.skipUnless(CHROME, "needs Chrome")
class PageTest(Fake):
    def setUp(self):
        # Chrome can still write to its profile while the folder goes
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.data = self.root / "data"
        patch(self, nvidia, "_elsewhere", lambda: False)
        patch(self, models, "model_state", lambda data, name: "installed")
        self.project = Project(self.data)
        self.job = transcribe.Job(self.project, FakeEngine)

    def page(self, rows, cuda, old_driver=False):
        """The page's parts as text, for a computer with these cards."""
        self.use(smi(rows, old_driver))
        patch(self, transcribe, "cuda_count", lambda: cuda)
        httpd = server.make_server("127.0.0.1", 0, self.project, self.job)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            dom = subprocess.run(
                [
                    CHROME,
                    "--headless=new",
                    "--disable-gpu",
                    "--no-sandbox",
                    f"--user-data-dir={tempfile.mkdtemp(dir=self.root)}",
                    "--virtual-time-budget=5000",
                    "--dump-dom",
                    f"http://127.0.0.1:{httpd.server_address[1]}",
                ],
                capture_output=True,
                text=True,
                timeout=60,
                env={**os.environ, "HOME": str(self.root)},
            ).stdout
        finally:
            httpd.shutdown()
            httpd.server_close()
            httpd.installs.close()
        part = {}
        for name in ("envBox", "gpuHint", "nvidia", "modelHint"):
            found = re.search(
                rf'id="{name}"[^>]*>(.*?)(?=<details|<div class="field"|$)', dom, re.S
            )
            text = found[1].split('<div class="small" id="nvidia"')[0] if found else ""
            part[name] = re.sub(r"<[^>]+>", " ", text)
        used = re.search(r'class="mrow on"[^>]*data-name="([^"]+)"', dom)
        part["model"] = used and used[1]
        part["delete"] = 'aria-label="Delete NVIDIA files"' in dom
        return part

    def test_the_offer_says_that_large_models_do_not_fit(self):
        page = self.page([("617.42", "4096", "7.5")], cuda=0)
        self.assertIn("too small for the large models", page["nvidia"])

    def test_a_card_too_small_for_the_large_models(self):
        patch(self, nvidia, "installed", lambda data: True)
        page = self.page([("617.42", "4096", "7.5")], cuda=1)
        self.assertEqual(page["model"], "small")
        self.assertIn("too small for the large models", page["gpuHint"])
        self.assertNotIn("Much faster", page["gpuHint"])

    def test_a_card_that_fits_the_large_models(self):
        patch(self, nvidia, "installed", lambda data: True)
        page = self.page([("617.42", "6144", "8.6")], cuda=1)
        self.assertEqual(page["model"], "large-v3")
        self.assertIn("Much faster", page["gpuHint"])
        self.assertNotIn("too small", page["gpuHint"])

    def test_an_old_driver_message_names_the_cards_it_helps(self):
        page = self.page([("391.35", "6144", "")], cuda=0, old_driver=True)
        self.assertIn("GTX 16 series, RTX 20 series, or newer", page["nvidia"])
        self.assertNotIn("slower than your NVIDIA", page["envBox"])

    def test_old_files_have_a_delete_button(self):
        nvidia.folder(self.data).mkdir(parents=True)
        page = self.page([], cuda=0)
        self.assertIn("Old NVIDIA files", page["nvidia"])
        self.assertTrue(page["delete"])


if __name__ == "__main__":
    unittest.main()
