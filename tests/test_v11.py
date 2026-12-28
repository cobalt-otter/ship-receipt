"""Tests for strict field validation and Markdown Step Summary export."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "shipreceipt/example/evidence.json"


class ShipV11Tests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", "-m", "shipreceipt", *map(str, args)],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )

    def test_summary_md_created_and_exit_codes_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary = root / "summary.md"
            run = self.run_cli("check", "--evidence", EVIDENCE, "--out", root / "out",
                               "--summary-md", summary)
            self.assertEqual(run.returncode, 0, run.stderr)
            text = summary.read_text(encoding="utf-8")
            self.assertIn("# ShipReceipt · PASS", text)
            for check_id in ("local", "main", "tag", "ci", "assets"):
                self.assertIn(f"| {check_id} |", text)

            again = self.run_cli("check", "--evidence", EVIDENCE, "--out", root / "out2",
                                 "--summary-md", summary)
            self.assertEqual(again.returncode, 2)
            self.assertFalse((root / "out2").exists())
            self.assertEqual(summary.read_text(encoding="utf-8"), text)

    def test_drift_still_writes_summary_and_returns_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = json.loads(EVIDENCE.read_text(encoding="utf-8"))
            data["main"]["sha"] = "0" * len(data["target"]["sha"])
            data["main"]["tree"] = "1" * len(data["target"]["tree"])
            manifest = root / "drift.json"
            manifest.write_text(json.dumps(data), encoding="utf-8")
            summary = root / "drift.md"
            run = self.run_cli("check", "--evidence", manifest, "--out", root / "out",
                               "--summary-md", summary)
            self.assertEqual(run.returncode, 1, run.stderr)
            self.assertIn("| main | drift |", summary.read_text(encoding="utf-8"))

    def test_strict_fields_rejects_typos_only_when_requested(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = json.loads(EVIDENCE.read_text(encoding="utf-8"))
            data["expected_asset"] = data.pop("expected_assets")
            data["release"]["extra_note"] = "typo"
            manifest = root / "typo.json"
            manifest.write_text(json.dumps(data), encoding="utf-8")

            legacy = self.run_cli("check", "--evidence", manifest, "--out", root / "legacy")
            self.assertEqual(legacy.returncode, 1, legacy.stderr)  # ignored -> unknown, not input error 2

            strict = self.run_cli("check", "--evidence", manifest, "--out", root / "strict",
                                  "--strict-fields")
            self.assertEqual(strict.returncode, 2)
            self.assertFalse((root / "strict").exists())

            good = self.run_cli("demo", "--out", root / "demo-ok")
            self.assertEqual(good.returncode, 0, good.stderr)

    def test_strict_fields_accepts_valid_demo_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self.run_cli("check", "--evidence", EVIDENCE, "--out",
                               Path(tmp) / "out", "--strict-fields")
            self.assertEqual(run.returncode, 0, run.stderr)


if __name__ == "__main__":
    unittest.main()
