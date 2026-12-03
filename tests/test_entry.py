"""Offline entry-point and input-handling regressions."""
import json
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
