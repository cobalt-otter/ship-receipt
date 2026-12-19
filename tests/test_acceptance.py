"""End-to-end acceptance cases for the offline ShipReceipt entry point."""

import hashlib
import html
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
TARGET_SHA = "1" * 40
TARGET_TREE = "2" * 40
OTHER_SHA = "3" * 40
OTHER_TREE = "4" * 40
TAG_OBJECT = "5" * 40
CHECK_IDS = {"local", "main", "tag", "ci", "assets"}
ASSET_NAME = "bundle.bin"
ASSET_BYTES = b"small synthetic release bundle\n"


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def offline_environment():
    required = {"path", "pathext", "systemroot", "windir", "temp", "tmp", "tmpdir"}
    env = {key: value for key, value in os.environ.items() if key.lower() in required}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONIOENCODING="utf-8",
    )
    return env


def ci_run(head_sha, run_number, conclusion="success", *, run_attempt=1):
    return {
        "id": 1000 + run_number,
        "head_sha": head_sha,
        "status": "in_progress" if conclusion is None else "completed",
        "conclusion": conclusion,
        "run_number": run_number,
        "run_attempt": run_attempt,
    }


class ShipReceiptAcceptanceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="shipreceipt-acceptance-")
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.fixture = self.workspace / "evidence"
        self.fixture.mkdir()
        self.evidence_path = self.fixture / "manifest.json"
        self.expected_asset = self.fixture / "expected" / ASSET_NAME
        self.published_asset = self.fixture / "published" / ASSET_NAME
        for path in (self.expected_asset, self.published_asset):
            path.parent.mkdir()
            path.write_bytes(ASSET_BYTES)

        self.manifest = {
            "schema_version": 1,
            "repository": "example/fixture",
            "target": {"sha": TARGET_SHA, "tree": TARGET_TREE},
            "local": {"sha": TARGET_SHA, "tree": TARGET_TREE, "dirty": False},
            "main": {"sha": TARGET_SHA, "tree": TARGET_TREE},
            "expected_tag": "v1.0.0",
            "tag": {
                "name": "v1.0.0",
                "kind": "annotated",
                "object_sha": TAG_OBJECT,
                "commit_sha": TARGET_SHA,
            },
            "ci": {"workflow": "CI", "runs": [ci_run(TARGET_SHA, 1)]},
            "release": {
                "tag_name": "v1.0.0",
                "draft": False,
                "published_at": "2026-01-01T00:00:00Z",
                "assets": [
                    {
                        "id": 2001,
                        "name": ASSET_NAME,
                        "size": len(ASSET_BYTES),
                        "digest": "sha256:" + sha256(ASSET_BYTES),
                        "file": "published/" + ASSET_NAME,
                    }
                ],
            },
            "expected_assets": [{"name": ASSET_NAME, "file": "expected/" + ASSET_NAME}],
        }
        self.env = offline_environment()
        self.invocations = 0

    def invoke(self, *, evidence_bytes=None, repo=None):
        if evidence_bytes is None:
            evidence_bytes = json.dumps(self.manifest).encode("utf-8")
        self.evidence_path.write_bytes(evidence_bytes)
        self.invocations += 1
        output = self.workspace / ("receipt-" + str(self.invocations))
        command = [
            sys.executable,
            "-m",
            "shipreceipt",
            "check",
            "--evidence",
            str(self.evidence_path),
            "--out",
            str(output),
        ]
        if repo is not None:
            command.extend(["--repo", str(repo)])
        result = subprocess.run(
            command,
            cwd=ROOT,
            env=self.env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        return result, output

    def receipt(self, *, exit_code, overall=None, repo=None):
        result, output = self.invoke(repo=repo)
        self.assertEqual(result.returncode, exit_code, result.stdout + result.stderr)
        report = json.loads((output / "receipt.json").read_text(encoding="utf-8"))
        self.assertTrue((output / "receipt.html").read_bytes())
        if overall is None:
            self.assertIn(report["overall"], {"drift", "unknown"})
        else:
            self.assertEqual(report["overall"], overall)
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(len(report["checks"]), len(CHECK_IDS))
        self.assertEqual(set(checks), CHECK_IDS)
        for check in checks.values():
            self.assertIn(check["status"], {"pass", "drift", "unknown"})
            self.assertTrue(check["summary"])
            self.assertIsInstance(check["proof"], dict)
            self.assertIsInstance(check["next_action"], str)
            if check["status"] != "pass":
                self.assertTrue(check["next_action"])
        return checks, output

    def assert_invalid(self, raw):
        result, _ = self.invoke(evidence_bytes=raw)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertTrue(result.stderr.strip())
        self.assertNotIn("Traceback", result.stderr)
        return result.stderr

    def test_exact_match_with_annotated_tag(self):
        checks, _ = self.receipt(exit_code=0, overall="pass")
        self.assertEqual({check["status"] for check in checks.values()}, {"pass"})
        tag_proof = json.dumps(checks["tag"]["proof"])
        self.assertIn(TAG_OBJECT, tag_proof)
        self.assertIn(TARGET_SHA, tag_proof)
        self.assertIn(sha256(ASSET_BYTES), json.dumps(checks["assets"]["proof"]))

    def test_exact_match_with_lightweight_tag(self):
        self.manifest["tag"].update(kind="lightweight", object_sha=TARGET_SHA)
        checks, _ = self.receipt(exit_code=0, overall="pass")
        self.assertEqual(checks["tag"]["status"], "pass")
        self.assertIn("lightweight", json.dumps(checks["tag"]["proof"]))

    def test_main_with_different_commit_and_the_same_tree(self):
        self.manifest["main"]["sha"] = OTHER_SHA
        checks, _ = self.receipt(exit_code=1, overall="drift")
        self.assertEqual(checks["main"]["status"], "drift")
        self.assertEqual(checks["main"]["proof"]["relation"], "same_tree")
        for source in ("local", "tag", "ci", "assets"):
            self.assertEqual(checks[source]["status"], "pass")

    def test_main_with_different_tree(self):
        self.manifest["main"].update(sha=OTHER_SHA, tree=OTHER_TREE)
        checks, _ = self.receipt(exit_code=1, overall="drift")
        self.assertEqual(checks["main"]["status"], "drift")
        self.assertEqual(checks["main"]["proof"]["relation"], "different_tree")

    def test_stale_annotated_tag(self):
        self.manifest["tag"]["commit_sha"] = OTHER_SHA
        checks, _ = self.receipt(exit_code=1, overall="drift")
        self.assertEqual(checks["tag"]["status"], "drift")
        self.assertIn(OTHER_SHA, json.dumps(checks["tag"]["proof"]))
        self.assertEqual(checks["main"]["status"], "pass")

    def test_green_run_for_wrong_sha_cannot_pass(self):
        self.manifest["ci"]["runs"] = [ci_run(OTHER_SHA, 6)]
        checks, _ = self.receipt(exit_code=1)
        self.assertIn(checks["ci"]["status"], {"drift", "unknown"})
        self.assertEqual(checks["tag"]["status"], "pass")

    def test_newer_failure_overrides_older_success(self):
        failed = ci_run(TARGET_SHA, 6, "failure")
        older_green = ci_run(TARGET_SHA, 5)
        self.manifest["ci"]["runs"] = [older_green, failed]
        checks, _ = self.receipt(exit_code=1, overall="drift")
        self.assertEqual(checks["ci"]["status"], "drift")
        self.assertIn("failure", json.dumps(checks["ci"]["proof"]))

    def test_missing_attempt_on_older_run_does_not_hide_latest_result(self):
        older = ci_run(TARGET_SHA, 5, run_attempt=None)
        for conclusion, status, code in (("failure", "drift", 1), ("success", "pass", 0)):
            latest = ci_run(TARGET_SHA, 6, conclusion)
            for runs in ([older, latest], [latest, older]):
                with self.subTest(conclusion=conclusion, first=runs[0]["run_number"]):
                    self.manifest["ci"]["runs"] = runs
                    checks, _ = self.receipt(exit_code=code, overall=status)
                    self.assertEqual(checks["ci"]["status"], status)
                    self.assertEqual(checks["ci"]["proof"]["selected_run"], latest)

    def test_missing_attempt_on_potentially_latest_run_blocks_pass(self):
        latest = ci_run(TARGET_SHA, 6)
        for number in (None, 6, 7):
            with self.subTest(number=number):
                partial = dict(latest, id=None, run_number=number, run_attempt=None, conclusion=None)
                self.manifest["ci"]["runs"] = [partial, latest]
                checks, _ = self.receipt(exit_code=1, overall="unknown")
                self.assertEqual(checks["ci"]["status"], "unknown")

    def test_newer_pending_attempt_cannot_use_older_success(self):
        self.manifest["ci"]["runs"] = [
            ci_run(TARGET_SHA, 6),
            ci_run(TARGET_SHA, 7, None),
        ]
        checks, _ = self.receipt(exit_code=1)
        self.assertIn(checks["ci"]["status"], {"drift", "unknown"})

    def test_same_name_and_size_do_not_hide_different_download_bytes(self):
        prefix = b"x" * (1024 * 1024)
        expected_bytes = prefix + b"a"
        published_bytes = prefix + b"b"
        self.expected_asset.write_bytes(expected_bytes)
        self.published_asset.write_bytes(published_bytes)
        self.manifest["release"]["assets"][0].update(
            size=len(expected_bytes), digest="sha256:" + sha256(expected_bytes)
        )
        checks, _ = self.receipt(exit_code=1, overall="drift")
        self.assertEqual(checks["assets"]["status"], "drift")
        measured = json.dumps(checks["assets"]["proof"])
        self.assertIn(sha256(published_bytes), measured)
        self.assertIn(sha256(expected_bytes), measured)

    def test_matching_published_metadata_still_requires_matching_expected_bytes(self):
        published_bytes = b"!" + ASSET_BYTES[1:]
        self.published_asset.write_bytes(published_bytes)
        self.manifest["release"]["assets"][0]["digest"] = "sha256:" + sha256(published_bytes)
        checks, _ = self.receipt(exit_code=1, overall="drift")
        self.assertEqual(checks["assets"]["status"], "drift")

    def test_metadata_digest_disagrees_with_matching_files(self):
        self.manifest["release"]["assets"][0]["digest"] = "sha256:" + sha256(b"old bytes")
        checks, _ = self.receipt(exit_code=1, overall="drift")
        self.assertEqual(checks["assets"]["status"], "drift")

    def test_matching_metadata_without_published_bytes_is_unknown(self):
        self.published_asset.unlink()
        checks, _ = self.receipt(exit_code=1, overall="unknown")
        self.assertEqual(checks["assets"]["status"], "unknown")

    def test_draft_release_does_not_prove_publication(self):
        self.manifest["release"].update(draft=True, published_at=None)
        checks, _ = self.receipt(exit_code=1)
        self.assertIn(checks["assets"]["status"], {"drift", "unknown"})

    def test_unavailable_evidence_is_unknown(self):
        for source in ("local", "main", "tag", "ci", "release"):
            self.manifest[source] = None
        checks, _ = self.receipt(exit_code=1, overall="unknown")
        self.assertEqual({check["status"] for check in checks.values()}, {"unknown"})

    def test_invalid_json_and_short_sha_are_clear_errors(self):
        invalid_inputs = {
            "truncated JSON": b'{"schema_version":',
            "invalid UTF-8": b"\xff",
            "short object ID": json.dumps(
                {**self.manifest, "target": {"sha": TARGET_SHA[:8], "tree": TARGET_TREE}}
            ).encode("utf-8"),
        }
        for name, raw in invalid_inputs.items():
            with self.subTest(name=name):
                self.assert_invalid(raw)

    def test_oversized_valid_json_hits_the_input_bound(self):
        raw = json.dumps(self.manifest).encode("utf-8")
        diagnostic = self.assert_invalid(raw + b" " * (16 * 1024 * 1024))
        self.assertRegex(diagnostic.lower(), r"size|limit|large|bytes|exceed")

    def test_outputs_are_deterministic_and_escape_html(self):
        workflow = "CI <em>synthetic</em> & checks"
        self.manifest["ci"]["workflow"] = workflow
        _, first = self.receipt(exit_code=0, overall="pass")
        _, second = self.receipt(exit_code=0, overall="pass")
        for filename in ("receipt.json", "receipt.html"):
            self.assertEqual((first / filename).read_bytes(), (second / filename).read_bytes())
        page = (first / "receipt.html").read_text(encoding="utf-8")
        self.assertIn(html.escape(workflow), page)
        self.assertNotIn("<em>synthetic</em>", page)

    @unittest.skipUnless(shutil.which("git"), "Git is required for the live worktree case")
    def test_live_git_takes_precedence_and_detects_uncommitted_changes(self):
        repo = self.workspace / "git worktree"
        repo.mkdir()

        def git(*args):
            result = subprocess.run(
                ["git", "-C", str(repo), *args],
                env=self.env,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return result.stdout.strip()

        git("init", "--quiet", "--template=")
        tracked = repo / "tracked.txt"
        tracked.write_bytes(b"committed synthetic data\n")
        git("add", "--", tracked.name)
        git(
            "-c",
            "user.name=ShipReceipt Acceptance",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "-m",
            "Synthetic release target",
        )
        commit_sha = git("rev-parse", "HEAD")
        tree_sha = git("rev-parse", "HEAD^{tree}")
        self.manifest["target"] = {"sha": commit_sha, "tree": tree_sha}
        self.manifest["main"] = {"sha": commit_sha, "tree": tree_sha}
        self.manifest["tag"]["commit_sha"] = commit_sha
        self.manifest["ci"]["runs"] = [ci_run(commit_sha, 1)]

        checks, _ = self.receipt(exit_code=0, overall="pass", repo=repo)
        self.assertIn(commit_sha, json.dumps(checks["local"]["proof"]))
        tracked.write_bytes(b"uncommitted synthetic data\n")
        checks, _ = self.receipt(exit_code=1, overall="drift", repo=repo)
        self.assertEqual(checks["local"]["status"], "drift")
        self.assertEqual(checks["main"]["status"], "pass")
        self.assertEqual(git("rev-parse", "HEAD"), commit_sha)
        self.assertEqual(tracked.read_bytes(), b"uncommitted synthetic data\n")


if __name__ == "__main__":
    unittest.main()
