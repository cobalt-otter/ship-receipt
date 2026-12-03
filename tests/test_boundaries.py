"""Small false-pass regressions at the CLI and filesystem boundaries."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from shipreceipt.local import observe

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "shipreceipt/example"


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bundle = self.root / "bundle"
        shutil.copytree(EXAMPLE, self.bundle)
        self.data = json.loads((self.bundle / "evidence.json").read_text("utf-8"))

    def check(self):
        source = self.bundle / "evidence.json"
        source.write_text(json.dumps(self.data), encoding="utf-8")
        result = subprocess.run([sys.executable, "-m", "shipreceipt", "check", "--evidence",
                                 str(source), "--out", str(self.root / "out")], cwd=ROOT,
                                capture_output=True, text=True, timeout=15)
        self.assertIn(result.returncode, (1, 2), result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        if result.returncode == 1:
            receipt = json.loads((self.root / "out/receipt.json").read_text("utf-8"))
            self.assertIn(receipt["overall"], ("unknown", "drift"))
        return result

    def test_same_path_cannot_verify_both_sides(self):
        self.data["expected_assets"][0]["file"] = "downloaded.txt"
        self.check()

    def test_path_outside_bundle_is_rejected(self):
        outside = self.root / "outside.txt"
        outside.write_bytes((self.bundle / "expected.txt").read_bytes())
        self.data["expected_assets"][0]["file"] = "../outside.txt"
        self.check()

    def test_link_to_bytes_outside_bundle_is_rejected(self):
        outside = self.root / "outside.txt"
        expected = self.bundle / "expected.txt"
        expected.rename(outside)
        try:
            expected.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("host does not permit unprivileged symlinks")
        self.check()

    def test_empty_expected_set_cannot_pass_asset_check(self):
        self.data["expected_assets"] = []
        self.data["release"]["assets"] = []
        self.check()

    def test_new_attempt_of_same_run_replaces_old_success(self):
        old = self.data["ci"]["runs"][0]
        self.data["ci"]["runs"].append(dict(old, run_attempt=2, conclusion="failure"))
        self.check()

    def test_conflicting_run_identity_across_attempts_cannot_pass(self):
        old = self.data["ci"]["runs"][0]
        self.data["ci"]["runs"].append(dict(old, run_attempt=2, id=old["id"] + 100))
        self.assertEqual(self.check().returncode, 1)

    def test_large_integer_is_rejected_before_conversion(self):
        self.data["ci"]["runs"][0]["id"] = 10**128
        self.assertEqual(self.check().returncode, 2)

    def test_collection_metadata_must_be_bounded_strings(self):
        self.data["collection_notes"] = [None]
        self.assertEqual(self.check().returncode, 2)

    @unittest.skipUnless(shutil.which("git"), "Git is required")
    def test_hidden_index_state_never_counts_as_clean(self):
        repo = self.root / "repo"
        repo.mkdir()
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], env=env, check=True,
                           capture_output=True, timeout=10)
        git("init", "--template=")
        tracked = repo / "sample"
        tracked.write_bytes(b"committed\n")
        git("add", "sample")
        git("-c", "user.name=Example", "-c", "user.email=example@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-m", "synthetic")
        self.assertIs(observe(repo)["dirty"], False)
        git("update-index", "--assume-unchanged", "sample")
        tracked.write_bytes(b"uncommitted\n")
        self.assertIsNone(observe(repo)["dirty"])
