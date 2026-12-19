import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DistributionTests(unittest.TestCase):
    def test_build_with_unicode_filename_and_legacy_redirect(self):
        with tempfile.TemporaryDirectory() as folder:
            app = Path(folder) / "离线 工具.pyz"
            result = subprocess.run(
                [sys.executable, str(ROOT / "tools/build.py"), str(app)],
                cwd=folder, capture_output=True, timeout=15,
                env={**os.environ, "PYTHONIOENCODING": "cp1252:strict"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            digest = hashlib.sha256(app.read_bytes()).hexdigest()
            self.assertEqual(result.stdout.decode("utf-8").splitlines(), [digest + " " + app.name])

    def test_rebuild_and_run_outside_checkout(self):
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            outputs = [tmp / "one.pyz", tmp / "two.pyz"]
            for out in outputs:
                result = subprocess.run([sys.executable, str(ROOT / "tools/build.py"), str(out)],
                                        cwd=tmp, capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(hashlib.sha256(outputs[0].read_bytes()).digest(),
                             hashlib.sha256(outputs[1].read_bytes()).digest())
            result = subprocess.run([sys.executable, str(outputs[0]), "demo", "--out", "receipt"],
                                    cwd=tmp, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((tmp / "receipt/receipt.json").is_file())
