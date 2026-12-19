"""Offline entry-point and input-handling regressions."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class EntryTests(unittest.TestCase):
    def invoke(self, *args):
        return subprocess.run([sys.executable, "-m", "shipreceipt", *map(str, args)],
                              cwd=ROOT, capture_output=True, text=True, timeout=15)

    def test_ascii_stdout_preserves_verdict_for_unicode_output_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "回执"
            result = subprocess.run(
                [sys.executable, "-m", "shipreceipt", "demo", "--out", str(output)],
                cwd=ROOT, capture_output=True, timeout=15,
                env={**os.environ, "PYTHONIOENCODING": "ascii:strict"})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(result.stdout.startswith(b"PASS "))
            self.assertIn(b"receipt.json", result.stdout)
            report = json.loads((output / "receipt.json").read_text("utf-8"))
            self.assertEqual(report["overall"], "pass")

    def test_version(self):
        result = self.invoke("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("1.0.0", result.stdout)

    def test_demo_unknown_and_report(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result = self.invoke("check", "--evidence", ROOT / "shipreceipt/example/evidence.json",
                                 "--out", root / "run")
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads((root / "run/receipt.json").read_text("utf-8"))
            self.assertEqual(report["overall"], "pass")
            self.assertEqual(report["source"], "supplied evidence")
            self.assertIn("ShipReceipt", (root / "run/receipt.html").read_text("utf-8"))

    def test_check_explains_when_given_a_receipt_instead_of_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bundle = root / "demo"
            demo = self.invoke("demo", "--out", bundle)
            self.assertEqual(demo.returncode, 0, demo.stderr)
            output = root / "replay"
            result = self.invoke("check", "--evidence", bundle / "receipt.json", "--out", output)
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn("receipt", result.stderr)
            self.assertIn("evidence.json", result.stderr)
            self.assertFalse(output.exists())

            # Evidence is identified by contents, even under a misleading filename.
            (bundle / "receipt.json").rename(bundle / "saved-report.json")
            (bundle / "evidence.json").rename(bundle / "receipt.json")
            replay = self.invoke("check", "--evidence", bundle / "receipt.json", "--out", output)
            self.assertEqual(replay.returncode, 0, replay.stderr)

    def test_duplicate_key_is_rejected_without_partial_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest = root / "bad.json"
            manifest.write_text('{"local":null,"local":null}', encoding="utf-8")
            result = self.invoke("check", "--evidence", manifest, "--out", root / "run")
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn("duplicate", result.stderr.lower())
            self.assertFalse((root / "run").exists())

    def test_output_directory_cannot_clobber_input(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest = ROOT / "shipreceipt/example/evidence.json"
            marker = root / "receipt.json"
            marker.write_text("keep", encoding="utf-8")
            result = self.invoke("check", "--evidence", manifest, "--out", root)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(marker.read_text("utf-8"), "keep")
