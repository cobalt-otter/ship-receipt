"""Reconcile bounded, observer-supplied release evidence without network access."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional


MAX_RUNS = 500
MAX_ASSETS = 100
MAX_ASSET_BYTES = 64 * 1024 * 1024
MAX_TOTAL_ASSET_BYTES = 256 * 1024 * 1024
_READ_CHUNK = 1024 * 1024
_OBJECT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", re.IGNORECASE)
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}", re.IGNORECASE)
_REPOSITORY = re.compile(r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9_.-]{1,100}", re.IGNORECASE | re.ASCII)
_UNSAFE_TEXT = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")
_WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    prefix + suffix for prefix in ("COM", "LPT") for suffix in "123456789¹²³"
}

Record = dict[str, Any]
Validator = Callable[[Any, str], Any]


def _text(value: Any, label: str, limit: int = 256) -> str:
    if (not isinstance(value, str) or len(value) > limit or not value.strip()
            or _UNSAFE_TEXT.search(value)):
        raise ValueError(f"{label} must be nonblank text of at most {limit} characters")
    return value


def _oid(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _OBJECT_ID.fullmatch(value):
        raise ValueError(f"{label} must be a full 40- or 64-character Git object ID")
    return value.lower()


def _digest(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError(f"{label} must be a sha256 digest with 64 hexadecimal digits")
    return value.lower()


def _boolean(value: Any, label: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{label} must be true, false, or null")
    return value


def _integer(value: Any, label: str, minimum: int = 1) -> int:
    if type(value) is not int or not minimum <= value < 2**63:
        raise ValueError(f"{label} must be an integer between {minimum} and {2**63 - 1}")
    return value


def _size(value: Any, label: str) -> int:
    return _integer(value, label, minimum=0)


def _tag_kind(value: Any, label: str) -> str:
    if value not in ("annotated", "lightweight"):
        raise ValueError(f"{label} must be annotated or lightweight")
    return value


def _published_at(value: Any, label: str) -> str:
    value = _text(value, label, limit=64)
    iso_value = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        timestamp = datetime.fromisoformat(iso_value)
    except ValueError:
        raise ValueError(f"{label} must be an ISO 8601 timestamp with a timezone") from None
    if timestamp.tzinfo is None:
        raise ValueError(f"{label} must be an ISO 8601 timestamp with a timezone")
    return value


def _relative_file(value: Any, label: str) -> str:
    value = _text(value, label, limit=1024)
    parts = value.split("/")
    if len(parts) > 32 or set(value).intersection('\\:<>"|?*'):
        raise ValueError(f"{label} must be a portable relative file path with / separators")
    for part in parts:
        stem = part.partition(".")[0].rstrip(" ").upper()
        if (not part or len(part) > 255 or part.endswith((".", " "))
                or stem in _WINDOWS_DEVICES):
            raise ValueError(f"{label} must be a portable relative file path with / separators")
    return value


def _record(raw: Any, label: str, fields: dict[str, Validator], *,
            nullable: bool = True) -> Record:
    if raw is None and nullable:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError(f"{label} must be an object")
    normalized = {}
    for name, validate in fields.items():
        value = raw.get(name)
        normalized[name] = None if value is None else validate(value, f"{label}.{name}")
    return normalized


def _records(raw: Any, label: str, maximum: int,
             fields: dict[str, Validator]) -> list[Record]:
    if not isinstance(raw, list) or len(raw) > maximum:
        raise ValueError(f"{label} must be an array of at most {maximum} objects")
    return [
        _record(row, f"{label}[{index}]", fields, nullable=False)
        for index, row in enumerate(raw)
    ]


def _ci_runs(value: Any, label: str) -> list[Record]:
    return _records(value, label, MAX_RUNS, {
        "id": _integer,
        "head_sha": _oid,
        "status": _text,
        "conclusion": _text,
        "run_number": _integer,
        "run_attempt": _integer,
    })


def _expected_assets(value: Any, label: str) -> list[Record]:
    return _records(value, label, MAX_ASSETS, {"name": _text, "file": _relative_file})


def _published_assets(value: Any, label: str) -> list[Record]:
    return _records(value, label, MAX_ASSETS, {
        "id": _integer,
        "name": _text,
        "size": _size,
        "digest": _digest,
        "file": _relative_file,
    })


def _commit_record(raw: Any, label: str, *, local: bool = False) -> Record:
    fields = {"sha": _oid, "tree": _oid}
    if local:
        fields["dirty"] = _boolean
    record = _record(raw, label, fields)
    sha, tree = record["sha"], record["tree"]
    if sha is not None and tree is not None and len(sha) != len(tree):
        raise ValueError(f"{label}.sha and {label}.tree must use the same Git object format")
    return record


def _normalize(data: Any) -> Record:
    if not isinstance(data, dict):
        raise ValueError("manifest must be an object")
    version = data.get("schema_version")
    if type(version) is not int or version != 1:
        raise ValueError("manifest.schema_version must be 1")
    repository = data.get("repository")
    if (not isinstance(repository, str) or not _REPOSITORY.fullmatch(repository)
            or repository.split("/", 1)[1] in (".", "..")):
        raise ValueError("manifest.repository must use owner/repository form")

    declarations = _record(data, "manifest", {
        "expected_tag": _text, "expected_assets": _expected_assets,
    })
    return {
        **declarations,
        "repository": repository,
        "target": _commit_record(data.get("target"), "target"),
        "local": _commit_record(data.get("local"), "local", local=True),
        "main": _commit_record(data.get("main"), "main"),
        "tag": _record(data.get("tag"), "tag", {
            "name": _text,
            "kind": _tag_kind,
            "object_sha": _oid,
            "commit_sha": _oid,
        }),
        "ci": _record(data.get("ci"), "ci", {"workflow": _text, "runs": _ci_runs}),
        "release": _record(data.get("release"), "release", {
            "tag_name": _text,
            "draft": _boolean,
            "published_at": _published_at,
            "assets": _published_assets,
        }),
    }


def _check(identifier: str, status: str, summary: str, proof: Record,
           next_action: str = "") -> Record:
    return {
        "id": identifier, "status": status, "summary": summary,
        "proof": proof, "next_action": next_action,
    }


def _outcome(statuses: list[str]) -> str:
    if "drift" in statuses:
        return "drift"
    if "unknown" in statuses:
        return "unknown"
    return "pass"


def _matches(expected: Any, observed: Any) -> Optional[bool]:
    if expected is None or observed is None:
        return None
    return expected == observed


def _commit_check(identifier: str, observed: Record, target: Record) -> Record:
    dirty = observed.get("dirty")
    local = identifier == "local"
    label = "The local worktree" if local else "Remote main"
    commit_matches = _matches(target["sha"], observed["sha"])
    tree_matches = _matches(target["tree"], observed["tree"])
    proof = {
        **observed, "target_sha": target["sha"], "target_tree": target["tree"],
        "commit_matches": commit_matches, "tree_matches": tree_matches,
    }

    if tree_matches is False:
        relation = "different_tree"
        summary = f"{label} has a different committed tree."
    elif commit_matches is False:
        if tree_matches is True:
            relation = "same_tree"
            summary = f"{label} has a different commit with the same tree."
        else:
            relation = "different_commit"
            summary = f"{label} has a different commit."
    elif commit_matches is True and tree_matches is True:
        relation = "exact"
        summary = f"{label} matches the target commit and tree."
    else:
        relation = "unknown"
        summary = f"Commit or tree evidence is incomplete for {label.lower()}."
    proof["relation"] = relation

    if dirty is True:
        return _check(identifier, "drift", "The local worktree contains uncommitted changes.",
                      proof, "Commit or set aside local changes and collect fresh worktree evidence.")
    if relation in ("different_tree", "same_tree", "different_commit"):
        return _check(identifier, "drift", summary, proof,
                      "Reconcile the observed commit and tree with the intended release target.")
    if relation == "unknown" or (local and dirty is None):
        if relation == "exact":
            summary = "The committed tree matches. The local worktree state is unknown."
        return _check(identifier, "unknown", summary, proof,
                      "Collect the full commit and tree IDs and the local worktree state."
                      if local else "Collect the remote main commit and tree IDs.")
    if local:
        summary = "The local worktree is clean at the target commit and tree."
    return _check(identifier, "pass", summary, proof)


def _tag_check(tag: Record, expected: Optional[str], target_sha: Optional[str]) -> Record:
    issues = []
    if _matches(expected, tag["name"]) is False:
        issues.append("tag_name_mismatch")
    if _matches(target_sha, tag["commit_sha"]) is False:
        issues.append("tag_commit_mismatch")
    object_sha, commit_sha = tag["object_sha"], tag["commit_sha"]
    if object_sha is not None and commit_sha is not None and len(object_sha) != len(commit_sha):
        issues.append("tag_object_format_mismatch")
    object_matches = _matches(object_sha, commit_sha)
    if ((tag["kind"] == "annotated" and object_matches is True)
            or (tag["kind"] == "lightweight" and object_matches is False)):
        issues.append("tag_object_kind_mismatch")

    proof = {**tag, "expected_tag": expected, "target_sha": target_sha, "issues": issues}
    if issues:
        return _check("tag", "drift", "The tag evidence conflicts with the intended release.",
                      proof, "Inspect the named tag object and its peeled commit.")
    if expected is None or target_sha is None or None in tag.values():
        return _check("tag", "unknown", "Tag identity or peeled commit evidence is incomplete.",
                      proof, "Collect the intended tag name, tag object ID, kind, and peeled commit.")
    return _check("tag", "pass", f"The {tag['kind']} tag resolves to the target commit.", proof)


def _run_order(run: Record) -> Optional[tuple[int, int]]:
    if run["run_number"] is None or run["run_attempt"] is None:
        return None
    return run["run_number"], run["run_attempt"]


def _ci_check(ci: Record, target_sha: Optional[str]) -> Record:
    runs = ci["runs"]
    seen_shas = sorted({row["head_sha"] for row in runs or [] if row["head_sha"] is not None})
    proof = {
        "workflow": ci["workflow"], "target_sha": target_sha,
        "run_count": None if runs is None else len(runs), "observed_head_shas": seen_shas,
        "selected_run": None,
    }
    refresh = "Export the designated workflow's latest run and attempt for the full target SHA."
    if not runs or ci["workflow"] is None or target_sha is None:
        return _check("ci", "unknown", "Workflow, target commit, or run evidence is incomplete.",
                      proof, refresh)

    candidates = [row for row in runs if row["head_sha"] in (None, target_sha)]
    sortable = [
        order for row in candidates
        if row["head_sha"] == target_sha and (order := _run_order(row)) is not None
    ]
    if not sortable:
        if candidates:
            return _check("ci", "unknown", "Potential target runs have incomplete identity.",
                          proof, refresh)
        return _check("ci", "drift", "The supplied workflow runs refer to different commits.",
                      proof, refresh)

    latest = max(sortable)
    tied = [row for row in runs if _run_order(row) == latest]
    selected: Record = {"run_number": latest[0], "run_attempt": latest[1]}
    conflicts = []
    for field in ("id", "head_sha", "status", "conclusion"):
        observed = {row[field] for row in tied if row[field] is not None}
        selected[field] = next(iter(observed)) if len(observed) == 1 else None
        if len(observed) > 1:
            conflicts.append(field)
            proof.setdefault("conflicting_values", {})[field] = sorted(observed)

    # The run ID, run number, and head SHA stay fixed across attempts.
    identity = {"id": selected["id"], "run_number": latest[0], "head_sha": target_sha}
    mismatches = {field: set() for field in identity}
    for row in runs:
        same_id = _matches(row["id"], identity["id"]) is True
        same_number = row["run_number"] == identity["run_number"]
        if same_id or same_number:
            for field, expected in identity.items():
                if _matches(row[field], expected) is False:
                    mismatches[field].add(row[field])
    incompatible = {field: sorted(values) for field, values in mismatches.items() if values}
    if incompatible:
        conflicts.append("run_identity")
        proof["run_identity_conflicts"] = incompatible
    proof["selected_run"] = selected
    if conflicts:
        proof["conflicting_fields"] = conflicts
        return _check("ci", "drift", "The latest target run has conflicting evidence.",
                      proof, "Re-export consistent records for the selected run and attempt.")

    for row in candidates:
        # Attempts are ordered within a run, so an older run cannot overtake the latest.
        if row["run_number"] is not None and row["run_number"] < latest[0]:
            continue
        order = _run_order(row)
        if order is None or (row["head_sha"] is None and order >= latest):
            return _check("ci", "unknown", "A potentially newer target run lacks complete identity.",
                          proof, refresh)
    if any(row["id"] is None or row["status"] is None for row in tied):
        return _check("ci", "unknown", "The latest target run lacks complete identity or status.",
                      proof, refresh)
    if selected["status"] != "completed":
        return _check("ci", "unknown", "The latest target run is waiting for a completed result.",
                      proof, "Collect the outcome after the latest run completes.")
    if any(row["conclusion"] is None for row in tied):
        return _check("ci", "unknown", "The completed target run lacks a conclusion.", proof, refresh)
    if selected["conclusion"] != "success":
        return _check("ci", "drift", "The latest completed target run has an unsuccessful result.",
                      proof, "Inspect the exact run and resolve its conclusion.")
    return _check("ci", "pass", "The latest workflow attempt succeeded at the target commit.", proof)


class _ChangedAsset(OSError):
    """The opened file differs from the path evidence or changed during the read."""


def _inspect_node(info: os.stat_result, relative: str, *, directory: bool = False) -> None:
    attributes = getattr(info, "st_file_attributes", 0)
    reparse = attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if stat.S_ISLNK(info.st_mode) or reparse:
        raise ValueError(f"asset path {relative!r} contains a symbolic link or reparse point")
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected_type(info.st_mode):
        raise ValueError(f"asset path {relative!r} must lead through directories to a regular file")


_ASSET_OPEN_FLAGS = (
    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)
_SECURE_DIR_OPEN = (
    os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
    and os.stat in os.supports_follow_symlinks
    and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
)


def _checked_open(path: Any, before: os.stat_result, relative: str, *,
                  dir_fd: Optional[int] = None) -> int:
    _inspect_node(before, relative)
    descriptor = os.open(path, _ASSET_OPEN_FLAGS, dir_fd=dir_fd)
    try:
        opened = os.fstat(descriptor)
        _inspect_node(opened, relative)
        if not os.path.samestat(before, opened):
            raise _ChangedAsset()
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _open_with_dir_fd(base: Path, parts: list[str], relative: str) -> int:
    """Open each Unix path component relative to its verified parent descriptor."""
    parent = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in parts[:-1]:
            info = os.stat(component, dir_fd=parent, follow_symlinks=False)
            _inspect_node(info, relative, directory=True)
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=parent)
            os.close(parent)
            parent = child
        name = parts[-1]
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        return _checked_open(name, info, relative, dir_fd=parent)
    finally:
        os.close(parent)


def _open_portable(base: Path, parts: list[str], relative: str) -> int:
    root = base.resolve(strict=True)
    candidate = root
    for index, component in enumerate(parts):
        candidate = candidate / component
        info = candidate.lstat()
        _inspect_node(info, relative, directory=index < len(parts) - 1)
    if not candidate.resolve(strict=True).is_relative_to(root):
        raise ValueError(f"asset path {relative!r} resolves outside the evidence directory")
    descriptor = _checked_open(candidate, info, relative)
    try:
        if not candidate.resolve(strict=True).is_relative_to(root):
            raise _ChangedAsset()
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _snapshot(info: os.stat_result) -> tuple[int, int, int]:
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns


class _AssetReader:
    def __init__(self, base: Path) -> None:
        self.base = base
        self.bytes_read = 0

    def measure(self, relative: Optional[str]) -> tuple[Record, Optional[tuple[int, int]]]:
        proof = {"file": relative, "size": None, "digest": None, "reason": "missing_path"}
        if relative is None:
            return proof, None

        open_file = _open_with_dir_fd if _SECURE_DIR_OPEN else _open_portable
        try:
            descriptor = open_file(self.base, relative.split("/"), relative)
            try:
                before = os.fstat(descriptor)
                size = before.st_size
                if size > MAX_ASSET_BYTES:
                    proof["reason"] = "per_file_limit"
                    return proof, None
                if size > MAX_TOTAL_ASSET_BYTES - self.bytes_read:
                    proof["reason"] = "aggregate_limit"
                    return proof, None

                digest = hashlib.sha256()
                read = 0
                while read < size:
                    chunk = os.read(descriptor, min(_READ_CHUNK, size - read))
                    if not chunk:
                        break
                    read += len(chunk)
                    self.bytes_read += len(chunk)
                    digest.update(chunk)
                if read != size or _snapshot(before) != _snapshot(os.fstat(descriptor)):
                    raise _ChangedAsset()

                proof.update(size=read, digest="sha256:" + digest.hexdigest(), reason=None)
                identity = (before.st_dev, before.st_ino) if before.st_ino else None
                return proof, identity
            finally:
                os.close(descriptor)
        except _ChangedAsset:
            proof["reason"] = "file_changed"
        except (OSError, RuntimeError):
            proof["reason"] = "file_unavailable"
        return proof, None


def _by_name(rows: Optional[list[Record]]) -> tuple[dict[str, Record], list[str], int]:
    named = {}
    duplicates = set()
    unnamed = 0
    for row in rows or []:
        name = row["name"]
        if name is None:
            unnamed += 1
        elif name in named:
            duplicates.add(name)
        else:
            named[name] = row
    return named, sorted(duplicates), unnamed


def _asset_check(name: str, expected: Record, published: Optional[Record],
                 complete_inventory: bool, reader: _AssetReader) -> Record:
    expected_file = expected["file"]
    published_file = None if published is None else published["file"]
    metadata = {key: None if published is None else published[key]
                for key in ("id", "size", "digest")}
    local_bytes, local_identity = reader.measure(expected_file)
    if expected_file is not None and expected_file == published_file:
        published_bytes = {
            "file": published_file, "size": None, "digest": None, "reason": "same_file_identity",
        }
        published_identity = local_identity
    else:
        published_bytes, published_identity = reader.measure(published_file)
    issues = []
    unresolved = []
    if published is None:
        if complete_inventory:
            issues.append("selected_asset_missing")
        else:
            unresolved.append("published_inventory_incomplete")
    elif None in metadata.values():
        unresolved.append("published_metadata_incomplete")

    if expected_file is not None and (
        expected_file == published_file
        or (local_identity is not None and local_identity == published_identity)
    ):
        unresolved.append("same_file_identity")
    elif local_identity is None or published_identity is None:
        unresolved.append("independent_files_unconfirmed")
    for key in ("size", "digest"):
        values = (local_bytes[key], published_bytes[key], metadata[key])
        if len({value for value in values if value is not None}) > 1:
            issues.append(f"{key}_mismatch")
        if None in values:
            unresolved.append(f"{key}_evidence_incomplete")

    status = "drift" if issues else "unknown" if unresolved else "pass"
    return {
        "name": name, "status": status, "issues": issues, "unresolved": unresolved,
        "expected_bytes": local_bytes, "published_bytes": published_bytes,
        "release_metadata": metadata,
    }


def _release_check(release: Record, expected_tag: Optional[str],
                   expected_assets: Optional[list[Record]], base: Path) -> Record:
    published_assets = release["assets"]
    expected, repeated_expected, unnamed_expected = _by_name(expected_assets)
    published, repeated_published, unnamed_published = _by_name(published_assets)
    ids = Counter(row["id"] for row in published_assets or [] if row["id"] is not None)
    repeated_ids = sorted(identifier for identifier, count in ids.items() if count > 1)
    issues = []
    unresolved = []
    if _matches(expected_tag, release["tag_name"]) is False:
        issues.append("release_tag_mismatch")
    if release["draft"] is True:
        issues.append("draft_release")
    if repeated_expected or repeated_published or repeated_ids:
        issues.append("duplicate_asset_identity")
    publication_fields = ("tag_name", "draft", "published_at")
    if expected_tag is None or any(release[key] is None for key in publication_fields):
        unresolved.append("release_publication_incomplete")
    if not expected:
        unresolved.append("no_assets_selected")
    if unnamed_expected or unnamed_published:
        unresolved.append("unnamed_asset")
    if published_assets is None:
        unresolved.append("published_inventory_incomplete")

    reader = _AssetReader(base)
    ambiguous = set(repeated_expected) | set(repeated_published)
    items = []
    for name in sorted(expected):
        if name in ambiguous:
            items.append({"name": name, "status": "drift", "issues": ["duplicate_asset_name"]})
        else:
            items.append(_asset_check(name, expected[name], published.get(name),
                                      published_assets is not None and unnamed_published == 0,
                                      reader))
    proof = {
        "expected_tag": expected_tag, "tag_name": release["tag_name"], "draft": release["draft"],
        "published_at": release["published_at"], "issues": issues, "unresolved": unresolved,
        "repeated_expected_names": repeated_expected, "repeated_published_names": repeated_published,
        "repeated_published_ids": repeated_ids, "published_names": sorted(published),
        "items": items, "bytes_read": reader.bytes_read,
        "max_asset_bytes": MAX_ASSET_BYTES, "max_total_asset_bytes": MAX_TOTAL_ASSET_BYTES,
    }
    statuses = [item["status"] for item in items]
    if issues:
        statuses.append("drift")
    if unresolved:
        statuses.append("unknown")
    status = _outcome(statuses)
    if status == "drift":
        return _check("assets", status, "The release or selected asset evidence shows a mismatch.",
                      proof, "Inspect the release tag, asset inventory, and recorded size and digests.")
    if status == "unknown":
        return _check("assets", status, "Selected asset or publication evidence is incomplete.",
                      proof, "Supply release metadata and independent local and downloaded asset files.")
    return _check(
        "assets", status,
        "The selected files match the published asset sizes and SHA-256 digests.", proof,
    )


def _strict_keys(raw: Any, allowed: set[str], label: str) -> None:
    if raw is None or not isinstance(raw, dict):
        return
    extra = sorted(str(key) for key in (set(raw) - allowed))
    if extra:
        raise ValueError(f"{label} has unknown field(s): {', '.join(extra)[:160]}")


def reject_unknown_fields(data: Any) -> None:
    """Reject misspelled/unexpected manifest keys when strict mode is requested."""
    if not isinstance(data, dict):
        return
    _strict_keys(data, {"schema_version", "repository", "expected_tag", "expected_assets",
                        "target", "local", "main", "tag", "ci", "release"}, "manifest")
    for key in ("target", "local", "main"):
        _strict_keys(data.get(key), {"sha", "tree"} | ({"dirty"} if key == "local" else set()), key)
    _strict_keys(data.get("tag"), {"name", "kind", "object_sha", "commit_sha"}, "tag")
    ci = data.get("ci")
    _strict_keys(ci, {"workflow", "runs"}, "ci")
    if isinstance(ci, dict) and isinstance(ci.get("runs"), list):
        for i, row in enumerate(ci["runs"]):
            _strict_keys(row, {"id", "head_sha", "status", "conclusion", "run_number", "run_attempt"},
                         f"ci.runs[{i}]")
    release = data.get("release")
    _strict_keys(release, {"tag_name", "draft", "published_at", "assets"}, "release")
    if isinstance(release, dict) and isinstance(release.get("assets"), list):
        for i, row in enumerate(release["assets"]):
            _strict_keys(row, {"id", "name", "size", "digest", "file"}, f"release.assets[{i}]")
    if isinstance(data.get("expected_assets"), list):
        for i, row in enumerate(data["expected_assets"]):
            _strict_keys(row, {"name", "file"}, f"expected_assets[{i}]")


def reconcile(data: Any, base: Path, *, strict_fields: bool = False) -> Record:
    """Return separate release checks for a v1 evidence manifest.

    Missing observations yield unknown. Known conflicts yield drift. Malformed
    records and unsafe asset paths raise ValueError. Asset paths use forward
    slashes and are relative to the supplied evidence directory.
    """
    if strict_fields:
        reject_unknown_fields(data)
    manifest = _normalize(data)
    target = manifest["target"]
    expected_tag = manifest["expected_tag"]
    checks = [
        _commit_check("local", manifest["local"], target),
        _commit_check("main", manifest["main"], target),
        _tag_check(manifest["tag"], expected_tag, target["sha"]),
        _ci_check(manifest["ci"], target["sha"]),
        _release_check(manifest["release"], expected_tag, manifest["expected_assets"], Path(base)),
    ]
    return {
        "schema_version": 1, "repository": manifest["repository"], "target": target,
        "overall": _outcome([check["status"] for check in checks]), "checks": checks,
    }
