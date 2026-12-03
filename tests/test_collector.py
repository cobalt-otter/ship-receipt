"""Synthetic GitHub responses and stream checks for the read-only collector."""

import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from shipreceipt import collector


REPO = "example/ship-receipt"
REPO_PATH = "repos/example/ship-receipt"
TARGET = "1" * 40
TREE = "2" * 40
OLD = "3" * 40
FIRST_TAG = "4" * 40
SECOND_TAG = "5" * 40
TAG = "v1.0.0"
ACTION_PATH = f"{REPO_PATH}/actions/workflows/ci.yml/runs?head_sha={TARGET}&per_page=100"
ASSET_PATH = f"{REPO_PATH}/releases/assets/123"
ASSET_DIGEST = "sha256:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
REF_PATH = f"{REPO_PATH}/git/ref/tags/{TAG}"
RELEASE_PATH = f"{REPO_PATH}/releases/tags/{TAG}"


def git_object(kind, sha):
    return {"type": kind, "sha": sha, "url": "https://example.invalid/unused-object-url"}


def action_run(run_id, sha, number, attempt, status="completed", conclusion="success"):
    return {
        "id": run_id,
        "head_sha": sha,
        "path": ".github/workflows/ci.yml@main",
        "run_number": number,
        "run_attempt": attempt,
        "status": status,
        "conclusion": conclusion,
        "workflow_id": 154,
        "repository": {"full_name": REPO},
    }


def release_asset(asset_id, name, size, digest):
    return {
        "id": asset_id,
        "name": name,
        "size": size,
        "digest": digest,
        "state": "uploaded",
        "url": "https://example.invalid/unused-asset-api",
        "browser_download_url": "https://example.invalid/unused-asset-download",
    }


class CollectorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.report_dir = self.root / "report"
        self.report_dir.mkdir()
        self.build = self.root / "package.zip"
        self.build.write_bytes(b"abc")
        self.responses = {
            f"{REPO_PATH}/git/commits/{TARGET}": {"sha": TARGET, "tree": {"sha": TREE}},
            f"{REPO_PATH}/branches/main": {
                "name": "main",
                "commit": {"sha": TARGET, "commit": {"tree": {"sha": TREE}}},
            },
            REF_PATH: {
                "ref": f"refs/tags/{TAG}",
                "object": git_object("commit", TARGET),
            },
            ACTION_PATH: {"total_count": 1, "workflow_runs": [action_run(1, TARGET, 1, 1)]},
            RELEASE_PATH: {
                "id": 92,
                "tag_name": TAG,
                "draft": False,
                "published_at": "2026-12-03T03:00:00Z",
                "assets": [
                    release_asset(123, "package.zip", 3, ASSET_DIGEST),
                    release_asset(124, "extras.zip", 9, None),
                ],
                "zipball_url": "https://example.invalid/unused-source-archive",
            },
            ASSET_PATH: b"abc",
        }
        self.requests = []
        self.use_patch(patch.dict(os.environ, {"GH_TOKEN": "synthetic-token"}, clear=True))
        self.use_patch(patch.object(collector.shutil, "which", return_value="/synthetic/bin/gh"))
        self.use_patch(patch.object(collector, "_stream_command", side_effect=self.fake_github))

    def use_patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_github(self, command, output, limit, env, timeout):
        self.requests.append((command, env, timeout))
        route = command[-1]
        if route not in self.responses:
            raise AssertionError(f"Unexpected GitHub endpoint {route!r}")
        response = self.responses[route]
        if isinstance(response, Exception):
            raise response
        data = response if isinstance(response, bytes) else json.dumps(response).encode()
        if len(data) > limit:
            raise collector._Unavailable("response exceeded the byte limit")
        output.write(data)
        return len(data)

    def collect(self, expected=None):
        if expected is None:
            expected = [self.build]
        return collector.collect(REPO, TAG, "ci.yml", TARGET, expected, self.report_dir)

    def test_copies_the_explicit_asset_and_ignores_metadata_urls(self):
        report = self.collect(expected=[self.build, self.build])
        self.assertEqual(report["target"], {"sha": TARGET, "tree": TREE})
        self.assertEqual(report["main"], report["target"])
        self.assertEqual(report["tag"], {
            "name": TAG, "kind": "lightweight", "object_sha": TARGET, "commit_sha": TARGET
        })
        self.assertEqual(len(report["expected_assets"]), 1)
        self.assertEqual(len(report["release"]["assets"]), 1)
        expected = report["expected_assets"][0]
        asset = report["release"]["assets"][0]
        self.assertEqual(asset["id"], 123)
        self.assertEqual(asset["digest"], ASSET_DIGEST)
        self.assertEqual(asset["name"], expected["name"])
        self.assertEqual((self.report_dir / expected["file"]).read_bytes(), b"abc")
        self.assertEqual((self.report_dir / asset["file"]).read_bytes(), b"abc")
        self.assertEqual([command[-1] for command, _, _ in self.requests].count(ASSET_PATH), 1)
        command = next(command for command, _, _ in self.requests if command[-1] == ASSET_PATH)
        self.assertIn("Accept: application/octet-stream", command)
        self.assertNotIn(str(self.root), json.dumps(report))

    def test_uses_fixed_get_and_disables_cli_redirection_settings(self):
        with patch.dict(os.environ, {
            "GH_HOST": "example.invalid",
            "GH_REPO": "different/repo",
            "GH_DEBUG": "api",
            "GH_CONFIG_DIR": "/untrusted/config",
            "GH_TEST_HOST": "example.invalid",
            "HTTPS_PROXY": "https://example.invalid:1234",
        }):
            self.collect()
        for command, env, timeout in self.requests:
            self.assertEqual(command[1:6], ["api", "--hostname", "github.com", "--method", "GET"])
            for key in ("GH_HOST", "GH_REPO", "GH_DEBUG", "GH_CONFIG_DIR", "GH_TEST_HOST", "HTTPS_PROXY"):
                self.assertNotIn(key, env)
            self.assertEqual(env["GH_TOKEN"], "synthetic-token")
            self.assertEqual(env.get("GH_TELEMETRY"), "false")
            self.assertGreater(timeout, 0)

    def test_peels_nested_annotated_tag_without_using_embedded_urls(self):
        self.responses[REF_PATH]["object"] = git_object("tag", FIRST_TAG)
        self.responses[f"{REPO_PATH}/git/tags/{FIRST_TAG}"] = {
            "sha": FIRST_TAG, "object": git_object("tag", SECOND_TAG)
        }
        self.responses[f"{REPO_PATH}/git/tags/{SECOND_TAG}"] = {
            "sha": SECOND_TAG, "object": git_object("commit", OLD)
        }
        report = self.collect()
        self.assertEqual(report["tag"], {
            "name": TAG, "kind": "annotated", "object_sha": FIRST_TAG, "commit_sha": OLD
        })

    def test_tag_cycle_produces_unknown_instead_of_repeated_requests(self):
        self.responses[REF_PATH]["object"] = git_object("tag", FIRST_TAG)
        tag_path = f"{REPO_PATH}/git/tags/{FIRST_TAG}"
        self.responses[tag_path] = {"sha": FIRST_TAG, "object": git_object("tag", FIRST_TAG)}
        report = self.collect()
        self.assertIsNone(report["tag"])
        self.assertEqual([command[-1] for command, _, _ in self.requests].count(tag_path), 1)

    def test_requires_main_branch_name_and_target_identity(self):
        self.responses[f"{REPO_PATH}/branches/main"]["name"] = "former-main"
        self.responses[f"{REPO_PATH}/git/commits/{TARGET}"]["sha"] = OLD
        report = self.collect()
        self.assertIsNone(report["main"])
        self.assertEqual(report["target"], {"sha": TARGET, "tree": None})
        self.assertIsNotNone(report["tag"])

    def test_ci_filters_exact_sha_and_orders_by_run_and_attempt(self):
        first = action_run(1, TARGET, 1, 1)
        prior = action_run(2, TARGET, 2, 1)
        current = action_run(2, TARGET, 2, 2, "in_progress", None)
        stale = action_run(3, OLD, 3, 1)
        self.responses[ACTION_PATH] = {
            "total_count": 5, "workflow_runs": [stale, first, prior, current, current]
        }
        runs = self.collect()["ci"]["runs"]
        self.assertEqual([(run["id"], run["run_attempt"]) for run in runs], [(2, 2), (2, 1), (1, 1)])
        self.assertEqual(runs[0]["status"], "in_progress")
        self.assertIsNone(runs[0]["conclusion"])
        self.assertTrue(all(run["head_sha"] == TARGET for run in runs))

    def test_incomplete_ci_response_cannot_pass_from_old_green_row(self):
        self.responses[ACTION_PATH]["total_count"] = 101
        self.assertIsNone(self.collect()["ci"])

    def test_malformed_current_run_cannot_fall_back_to_green(self):
        current = action_run(2, TARGET, 2, 1, "queued", None)
        current["id"] = True
        self.responses[ACTION_PATH]["workflow_runs"].append(current)
        self.responses[ACTION_PATH]["total_count"] = 2
        self.assertIsNone(self.collect()["ci"])

    def test_conflicting_workflow_run_number_cannot_pass_from_old_green_row(self):
        self.responses[ACTION_PATH] = {
            "total_count": 2,
            "workflow_runs": [
                action_run(1, TARGET, 2, 1),
                action_run(1, TARGET, 1, 2, "in_progress", None),
            ],
        }
        self.assertIsNone(self.collect()["ci"])

    def test_preserves_declared_digest_and_different_downloaded_bytes(self):
        self.responses[ASSET_PATH] = b"xyz"
        asset = self.collect()["release"]["assets"][0]
        self.assertEqual(asset["digest"], ASSET_DIGEST)
        self.assertEqual((self.report_dir / asset["file"]).read_bytes(), b"xyz")

    def test_draft_release_produces_no_published_evidence(self):
        self.responses[RELEASE_PATH]["draft"] = True
        report = self.collect()
        self.assertIsNone(report["release"])
        self.assertNotIn(ASSET_PATH, [command[-1] for command, _, _ in self.requests])

    def test_unavailable_sections_preserve_available_evidence(self):
        self.responses[ACTION_PATH] = collector._Unavailable("GitHub API request failed")
        self.responses[ASSET_PATH] = collector._Unavailable("GitHub API request failed")
        report = self.collect()
        self.assertIsNone(report["ci"])
        self.assertEqual(report["main"]["sha"], TARGET)
        self.assertIsNone(report["release"]["assets"][0]["file"])
        self.assertFalse((self.report_dir / "published" / "123.bin").exists())
        self.assertTrue(report["collection_notes"])

    def test_missing_expected_bytes_are_reported_as_missing(self):
        self.build.unlink()
        report = self.collect()
        self.assertEqual(report["expected_assets"], [{"name": "package.zip", "file": None}])
        self.assertIsNotNone(report["release"]["assets"][0]["file"])

    def test_rejects_ambiguous_local_names_before_github_calls(self):
        other = self.root / "other" / self.build.name
        with self.assertRaises(ValueError):
            self.collect([self.build, other])
        self.assertEqual(self.requests, [])

    def test_rejects_outside_endpoint_inputs_before_github_calls(self):
        for args in (
            ("../different/repo", TAG, "ci.yml"),
            (REPO, "../tags/v1", "ci.yml"),
            (REPO, TAG, "https://example.invalid/ci.yml"),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                collector.collect(*args, TARGET, [self.build], self.report_dir)
        self.assertEqual(self.requests, [])

    def test_oversized_local_and_published_assets_are_unavailable(self):
        with patch.object(collector, "MAX_ASSET_BYTES", 2):
            report = self.collect()
        self.assertIsNone(report["expected_assets"][0]["file"])
        self.assertIsNone(report["release"]["assets"][0]["file"])
        self.assertNotIn(ASSET_PATH, [command[-1] for command, _, _ in self.requests])


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.process_env = {
            key: value for key, value in os.environ.items()
            if key.upper() in {"SYSTEMROOT", "WINDIR"}
        }

    def test_preserves_binary_payload(self):
        result = io.BytesIO()
        count = collector._stream_command(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(bytes(range(256)))"],
            result,
            256,
            self.process_env,
            3,
        )
        self.assertEqual(count, 256)
        self.assertEqual(result.getvalue(), bytes(range(256)))

    def test_aborts_and_never_writes_more_than_limit(self):
        result = io.BytesIO()
        with self.assertRaises(collector._Unavailable):
            collector._stream_command(
                [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'x' * 100_000)"],
                result,
                4,
                self.process_env,
                3,
            )
        self.assertLessEqual(len(result.getvalue()), 4)

    def test_timeout_interrupts_a_blocking_child(self):
        started = time.monotonic()
        with self.assertRaises(collector._Unavailable):
            collector._stream_command(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                io.BytesIO(),
                10,
                self.process_env,
                0.1,
            )
        self.assertLess(time.monotonic() - started, 10)


if __name__ == "__main__":
    unittest.main()
