"""Collect a bounded evidence snapshot from GitHub.com using read-only gh API calls."""

from contextlib import suppress
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import threading
import time
from typing import BinaryIO, Callable
from urllib.parse import quote


MAX_ASSET_BYTES = 32 * 1024 * 1024
MAX_TOTAL_ASSET_BYTES = 128 * 1024 * 1024
MAX_ASSETS = 8
_MAX_METADATA_BYTES = 4 * 1024 * 1024
_MAX_ASSET_ROWS = 1000
_MAX_TAG_DEPTH = 8
_MAX_RUNS = 100
_MAX_ID = 2**63 - 1
_API_TIMEOUT = 15
_COLLECTION_TIMEOUT = 75
_CHUNK_SIZE = 64 * 1024

_REPOSITORY = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9_.-]{1,100}")
_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./+-]{0,127}")
_WORKFLOW = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,122}\.ya?ml")
_ASSET = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}")
_HASH = re.compile(r"[0-9a-fA-F]{40}")
_DIGEST = re.compile(r"sha256:[0-9a-fA-F]{64}")
_RUN_RESULT = re.compile(r"[a-z][a-z0-9_]{0,31}")
_UTC_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


class _Unavailable(RuntimeError):
    """An observation could not be made. Messages are safe to share."""


def _bounded_copy(source: BinaryIO, output: BinaryIO, limit: int) -> int:
    count = 0
    while True:
        block = source.read(min(_CHUNK_SIZE, limit - count + 1))
        if not block:
            return count
        if count + len(block) > limit:
            raise _Unavailable("response exceeded the byte limit")
        output.write(block)
        count += len(block)


def _stream_command(command, output, limit, env, timeout):
    try:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=env,
        )
        with process:
            expired = threading.Event()

            def cancel_request():
                expired.set()
                with suppress(OSError):
                    process.kill()

            timer = threading.Timer(timeout, cancel_request)
            timer.daemon = True
            timer.start()
            try:
                count = _bounded_copy(process.stdout, output, limit)
                status = process.wait()
            finally:
                timer.cancel()
                if process.poll() is None:
                    with suppress(OSError):
                        process.kill()
            if expired.is_set():
                raise _Unavailable("GitHub API request timed out")
            if status:
                raise _Unavailable("GitHub API request failed or access was unavailable")
            return count
    except OSError:
        raise _Unavailable("GitHub CLI or output stream was unavailable") from None


def _gh_environment():
    # Keep installed gh's normal credentials and platform paths. Exclude host,
    # repo, proxy, debug, pager and test overrides.
    retained = {
        "APPDATA", "GH_TOKEN", "GITHUB_TOKEN", "HOME", "HOMEDRIVE", "HOMEPATH",
        "LOCALAPPDATA", "PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR",
        "USERPROFILE", "WINDIR", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR",
    }
    env = {name: value for name, value in os.environ.items() if name.upper() in retained}
    env.update({
        "GH_PROMPT_DISABLED": "1",
        "GH_NO_UPDATE_NOTIFIER": "1",
        "GH_TELEMETRY": "false",
        "NO_COLOR": "1",
    })
    return env


def _object(value):
    if not isinstance(value, dict):
        raise _Unavailable("GitHub response had an unexpected structure")
    return value


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _hash(value):
    if not _matches(_HASH, value):
        raise _Unavailable("GitHub did not return a full object SHA")
    return value.lower()


def _integer(value, minimum=1, maximum=_MAX_ID):
    if type(value) is not int or not minimum <= value <= maximum:
        raise _Unavailable("GitHub response had an invalid numeric field")
    return value


class _GitHub:
    def __init__(self, repository):
        self.base = f"repos/{repository}"
        self.program = shutil.which("gh.exe" if os.name == "nt" else "gh")
        self.env = _gh_environment()
        self.deadline = time.monotonic() + _COLLECTION_TIMEOUT

    def stream(self, endpoint, output, limit, *, binary=False):
        if self.program is None:
            raise _Unavailable("GitHub CLI is unavailable")
        timeout = min(_API_TIMEOUT, self.deadline - time.monotonic())
        if timeout <= 0:
            raise _Unavailable("GitHub collection time limit was reached")
        accept = "application/octet-stream" if binary else "application/vnd.github+json"
        return _stream_command(
            [self.program, "api", "--hostname", "github.com", "--method", "GET",
             "--header", f"Accept: {accept}", "--header", "X-GitHub-Api-Version: 2026-03-10",
             f"{self.base}/{endpoint}"],
            output, limit, self.env, timeout,
        )

    def json(self, endpoint):
        with io.BytesIO() as output:
            self.stream(endpoint, output, _MAX_METADATA_BYTES)
            try:
                return _object(json.loads(output.getvalue()))
            except (ValueError, RecursionError):
                raise _Unavailable("GitHub response was not valid JSON") from None


def _target_tree(github, target):
    result = github.json(f"git/commits/{target}")
    if _hash(result.get("sha")) != target:
        raise _Unavailable("GitHub returned a different target commit")
    return _hash(_object(result.get("tree")).get("sha"))


def _main(github):
    branch = github.json("branches/main")
    if branch.get("name") != "main":
        raise _Unavailable("GitHub did not return the main branch")
    commit = _object(branch.get("commit"))
    tree = _object(_object(commit.get("commit")).get("tree"))
    return {"sha": _hash(commit.get("sha")), "tree": _hash(tree.get("sha"))}


def _tag(github, tag):
    ref = github.json(f"git/ref/tags/{quote(tag, safe='/')}")
    if ref.get("ref") != f"refs/tags/{tag}":
        raise _Unavailable("GitHub returned a different tag reference")
    current = _object(ref.get("object"))
    root_sha = _hash(current.get("sha"))
    kind = "annotated" if current.get("type") == "tag" else "lightweight"
    visited = set()
    while True:
        sha = _hash(current.get("sha"))
        if current.get("type") == "commit":
            return {"name": tag, "kind": kind, "object_sha": root_sha, "commit_sha": sha}
        if current.get("type") != "tag":
            raise _Unavailable("tag did not resolve to a commit")
        if sha in visited or len(visited) >= _MAX_TAG_DEPTH:
            raise _Unavailable("tag chain was cyclic or exceeded its depth limit")
        visited.add(sha)
        annotated = github.json(f"git/tags/{sha}")
        if _hash(annotated.get("sha")) != sha:
            raise _Unavailable("GitHub returned a different annotated tag object")
        current = _object(annotated.get("object"))


def _ci(github, repository, workflow, target):
    endpoint = f"actions/workflows/{workflow}/runs?head_sha={target}&per_page={_MAX_RUNS}"
    result = github.json(endpoint)
    rows = result.get("workflow_runs")
    total = _integer(result.get("total_count"), minimum=0)
    if not isinstance(rows, list) or len(rows) != total or total > _MAX_RUNS:
        raise _Unavailable("workflow run response was incomplete or exceeded its result limit")
    records = {}
    number_by_id = {}
    id_by_number = {}
    for row in rows:
        run = _object(row)
        if _hash(run.get("head_sha")) != target:
            continue
        path = run.get("path")
        run_repo = _object(run.get("repository")).get("full_name")
        if (not isinstance(path, str) or path.partition("@")[0] != f".github/workflows/{workflow}"
                or not isinstance(run_repo, str) or run_repo.lower() != repository.lower()):
            raise _Unavailable("GitHub returned a run for a different workflow or repository")
        status = run.get("status")
        conclusion = run.get("conclusion")
        if not _matches(_RUN_RESULT, status) or (conclusion is not None and not _matches(_RUN_RESULT, conclusion)):
            raise _Unavailable("GitHub returned an invalid workflow status or conclusion")
        record = {
            "id": _integer(run.get("id")),
            "head_sha": target,
            "status": status,
            "conclusion": conclusion,
            "run_number": _integer(run.get("run_number")),
            "run_attempt": _integer(run.get("run_attempt")),
        }
        run_id, number = record["id"], record["run_number"]
        if number_by_id.setdefault(run_id, number) != number or id_by_number.setdefault(number, run_id) != run_id:
            raise _Unavailable("GitHub returned conflicting workflow run numbers")
        key = (run_id, record["run_attempt"])
        if records.setdefault(key, record) != record:
            raise _Unavailable("GitHub returned conflicting workflow attempt records")
    ordered = sorted(
        records.values(),
        key=lambda run: (run["run_number"], run["run_attempt"], run["id"]),
        reverse=True,
    )
    return {"workflow": workflow, "runs": ordered}


class _Copies:
    def __init__(self, destination):
        self.destination = destination
        self.remaining = MAX_TOTAL_ASSET_BYTES

    def save(self, relative, write: Callable, advertised_size=None):
        limit = min(MAX_ASSET_BYTES, self.remaining)
        if advertised_size is not None and advertised_size > limit:
            raise _Unavailable("asset exceeds the byte limit")
        file_path = self.destination / relative
        created = False
        complete = False
        try:
            file_path.parent.mkdir(exist_ok=True)
            with file_path.open("xb") as output:
                created = True
                try:
                    write(output, limit)
                finally:
                    self.remaining -= output.tell()
            complete = True
            return relative
        except OSError:
            raise _Unavailable("asset copy output was unavailable") from None
        finally:
            if created and not complete:
                with suppress(OSError):
                    file_path.unlink()


def _file_state(metadata):
    return (metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns)


def _copy_local(source, output, limit):
    try:
        before = source.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise _Unavailable("expected asset must be a regular file")
        if before.st_size > limit:
            raise _Unavailable("expected asset exceeds the byte limit")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(source, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or _file_state(opened) != _file_state(before):
                raise _Unavailable("expected asset changed before it could be read")
            count = _bounded_copy(stream, output, limit)
            if count != opened.st_size or _file_state(os.fstat(stream.fileno())) != _file_state(opened):
                raise _Unavailable("expected asset changed while it was read")
    except OSError:
        raise _Unavailable("expected asset was unavailable") from None


def _publication_timestamp(value):
    if _matches(_UTC_TIME, value):
        try:
            datetime.fromisoformat(value[:-1] + "+00:00")
        except ValueError:
            pass
        else:
            return value
    raise _Unavailable("release had no valid publication timestamp")


def _read_release(github, tag, names, copies, notes):
    release = github.json(f"releases/tags/{quote(tag, safe='')}")
    if release.get("tag_name") != tag or release.get("draft") is not False:
        raise _Unavailable("GitHub did not return a published release for this tag")
    published_at = _publication_timestamp(release.get("published_at"))
    rows = release.get("assets")
    if not isinstance(rows, list) or len(rows) > _MAX_ASSET_ROWS:
        raise _Unavailable("release asset list was unavailable or exceeded its result limit")
    seen_names = set()
    seen_ids = set()
    selected = []
    for item in rows:
        row = _object(item)
        name = row.get("name")
        if not isinstance(name, str):
            raise _Unavailable("release contained an invalid asset name")
        if name not in names:
            continue
        asset_id = _integer(row.get("id"))
        if name in seen_names or asset_id in seen_ids:
            raise _Unavailable("release contained ambiguous selected assets")
        seen_names.add(name)
        seen_ids.add(asset_id)
        size = _integer(row.get("size"), minimum=0)
        digest = row.get("digest")
        if _matches(_DIGEST, digest):
            digest = digest.lower()
        else:
            digest = None
            notes.append(f"Release asset {asset_id}: GitHub SHA-256 digest unavailable.")
        selected.append((row, {"id": asset_id, "name": name, "size": size, "digest": digest, "file": None}))

    assets = []
    for row, asset in sorted(selected, key=lambda entry: entry[1]["name"]):
        asset_id = asset["id"]
        if row.get("state") != "uploaded":
            notes.append(f"Release asset {asset_id}: upload is unavailable.")
        else:
            asset["file"] = _observe(
                notes,
                f"Release asset {asset_id}",
                lambda: copies.save(
                    f"published/{asset_id}.bin",
                    lambda output, limit: github.stream(
                        f"releases/assets/{asset_id}", output, limit, binary=True
                    ),
                    advertised_size=asset["size"],
                ),
            )
        assets.append(asset)
    return {"tag_name": tag, "draft": False, "published_at": published_at, "assets": assets}


def _observe(notes, label, read: Callable):
    try:
        return read()
    except _Unavailable as error:
        notes.append(f"{label}: {error}.")
        return None


def _validate_inputs(repository, tag, workflow, target, expected_files, destination):
    if not _matches(_REPOSITORY, repository) or repository.split("/")[1] in {".", ".."}:
        raise ValueError("Repository must be a GitHub.com owner/repository name.")
    if not _matches(_TAG, tag) or ".." in tag or any(
        not part or part.startswith(".") or part.endswith((".", ".lock"))
        for part in tag.split("/")
    ):
        raise ValueError("Tag must be a Git tag name using portable ASCII characters.")
    if not _matches(_WORKFLOW, workflow):
        raise ValueError("Workflow must be a .yml or .yaml filename, such as ci.yml.")
    if not _matches(_HASH, target):
        raise ValueError("GitHub target must be a full 40-character hexadecimal commit SHA.")
    if len(expected_files) > 4 * MAX_ASSETS:
        raise ValueError(f"Select at most {MAX_ASSETS} distinct expected asset names.")
    paths = {}
    for source in map(Path, expected_files):
        name = source.name
        if not _matches(_ASSET, name) or name.endswith("."):
            raise ValueError("Expected asset names must be portable ASCII filenames of up to 128 characters.")
        if paths.setdefault(name, source) != source:
            raise ValueError("Each expected asset name must identify one source file.")
    if len(paths) > MAX_ASSETS:
        raise ValueError(f"Select at most {MAX_ASSETS} distinct expected asset names.")
    try:
        if destination.is_symlink() or not destination.is_dir() or any(destination.iterdir()):
            raise ValueError("Evidence destination must be a newly created, empty directory.")
    except OSError:
        raise ValueError("Evidence destination is unavailable.") from None
    return paths


def collect(repository: str, tag: str, workflow: str, target_sha: str,
            expected_files: list[Path], destination: Path) -> dict:
    """Return a v1 evidence manifest and copy selected bytes under destination."""
    destination = Path(destination)
    paths = _validate_inputs(repository, tag, workflow, target_sha, expected_files, destination)
    target_sha = target_sha.lower()
    copies = _Copies(destination)
    notes = []
    expected = []
    for index, (name, path) in enumerate(sorted(paths.items()), start=1):
        relative = _observe(
            notes, f"Expected asset {index}",
            lambda: copies.save(f"expected/{index}.bin", lambda output, limit: _copy_local(path, output, limit)),
        )
        expected.append({"name": name, "file": relative})

    github = _GitHub(repository)
    tree = _observe(notes, "Target tree", lambda: _target_tree(github, target_sha))
    manifest = {
        "schema_version": 1,
        "repository": repository,
        "target": {"sha": target_sha, "tree": tree},
        "local": None,
        "main": _observe(notes, "Remote main", lambda: _main(github)),
        "expected_tag": tag,
        "tag": _observe(notes, "Remote tag", lambda: _tag(github, tag)),
        "ci": _observe(notes, "Workflow runs", lambda: _ci(github, repository, workflow, target_sha)),
        "release": _observe(
            notes, "Published release", lambda: _read_release(github, tag, paths, copies, notes)
        ),
        "expected_assets": expected,
    }
    if notes:
        manifest["collection_notes"] = notes
    return manifest
