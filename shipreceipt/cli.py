"""Command-line entry point for offline checks and optional GitHub collection."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from importlib import resources

from . import __version__
from .local import observe
from .report import canonical, render


MAX_MANIFEST = 1024 * 1024


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _manifest(path):
    if path.is_symlink():
        raise ValueError("evidence must be a regular JSON file")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("evidence must be a regular JSON file")
        if info.st_size > MAX_MANIFEST:
            raise ValueError("evidence exceeds the 1 MiB size limit")
        body = stream.read(MAX_MANIFEST + 1)
    if len(body) > MAX_MANIFEST:
        raise ValueError("evidence exceeds the 1 MiB size limit")
    def bad_constant(_):
        raise ValueError("non-finite number in JSON")
    def bounded_integer(token):
        if len(token) > 20:
            raise ValueError("integer exceeds the supported size")
        return int(token)

    obj = json.loads(body.decode("utf-8"), object_pairs_hook=_unique,
                     parse_constant=bad_constant, parse_int=bounded_integer)
    if not isinstance(obj, dict):
        raise ValueError("evidence must be a JSON object")
    if ({"overall", "checks", "source"} <= obj.keys() and isinstance(obj["checks"], list)
            and obj.keys().isdisjoint({"local", "main", "tag", "ci", "release", "expected_tag", "expected_assets"})):
        raise ValueError("--evidence points to a receipt. Use evidence.json from the original demo or collect bundle.")
    return obj


def _save_text(path, text):
    with path.open("x", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _parser():
    parser = argparse.ArgumentParser(prog="shipreceipt",
                                     description="Compare release evidence for one exact Git commit.")
    parser.add_argument("--version", action="version", version="ShipReceipt " + __version__)
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="run the self-contained synthetic example")
    check = commands.add_parser("check", help="reconcile a saved evidence bundle offline")
    collect = commands.add_parser("collect", help="collect GitHub.com evidence through gh (read-only)")
    for cmd in (demo, check, collect):
        cmd.add_argument("--out", required=True, type=Path, metavar="NEW_DIR",
                         help="new output directory in an existing parent")
    check.add_argument("--evidence", required=True, type=Path, metavar="JSON",
                       help="evidence manifest, such as evidence.json from demo or collect")
    for cmd in (check, collect):
        cmd.add_argument("--repo", type=Path, metavar="WORKTREE", help="inspect a trusted local Git worktree")
    collect.add_argument("--github", required=True, metavar="OWNER/REPO")
    collect.add_argument("--tag", required=True)
    collect.add_argument("--workflow", required=True, metavar="ci.yml")
    collect.add_argument("--target", required=True, metavar="FULL_COMMIT_SHA")
    collect.add_argument("--asset", action="append", required=True, type=Path, metavar="LOCAL_FILE",
                         help="expected local asset; match its basename (repeatable)")
    return parser


def _report(args, stage):
    from .core import reconcile
    local = observe(args.repo) if getattr(args, "repo", None) is not None else None
    if args.command == "check":
        data = _manifest(args.evidence)
        base = args.evidence.parent
        source = "supplied evidence"
    elif args.command == "collect":
        from .collector import collect
        data = collect(args.github, args.tag, args.workflow, args.target, args.asset, stage)
        data["collected_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        base = stage
        source = "GitHub CLI collection"
    else:
        example = resources.files("shipreceipt").joinpath("example")
        for name in ("evidence.json", "expected.txt", "downloaded.txt"):
            (stage / name).write_bytes(example.joinpath(name).read_bytes())
        data = _manifest(stage / "evidence.json")
        base = stage
        source = "bundled synthetic example"
    if local is not None:
        data["local"] = local
        source += " + local Git inspection"
    if args.command == "collect":
        _save_text(stage / "evidence.json", canonical(data))
    report = reconcile(data, base)
    report["source"] = source
    if "collected_at" in data:
        stamp = data["collected_at"]
        if not isinstance(stamp, str) or len(stamp) > 40:
            raise ValueError("collected_at must be an ISO 8601 timestamp with timezone")
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("collected_at must include a timezone")
        report["collected_at"] = stamp
    if "collection_notes" in data:
        notes = data["collection_notes"]
        if not isinstance(notes, list) or len(notes) > 100 or not all(
                isinstance(item, str) and len(item) <= 512 for item in notes):
            raise ValueError("collection_notes must contain at most 100 short strings")
        report["collection_notes"] = notes
    _save_text(stage / "receipt.json", canonical(report))
    _save_text(stage / "receipt.html", render(report))
    return report["overall"]


def main(argv=None):
    args = _parser().parse_args(argv)
    out = args.out.absolute()
    try:
        if ".git" in {part.casefold() for part in out.resolve().parts}:
            raise ValueError("choose an output directory outside Git metadata")
        if out.exists() or out.is_symlink():
            raise ValueError("--out already exists; choose a new directory")
        if not out.parent.is_dir():
            raise ValueError("--out needs an existing parent directory")
        # Publish the finished directory in one rename; temporary data is private to this run.
        with tempfile.TemporaryDirectory(dir=out.parent, prefix=".shipreceipt-") as tmp:
            stage = Path(tmp) / "result"
            stage.mkdir()
            overall = _report(args, stage)
            if os.name == "nt":
                stage.rename(out)  # Windows rename refuses an existing destination.
            else:
                out.mkdir()
                try:
                    stage.replace(out)
                except OSError:
                    out.rmdir()
                    raise
        receipt = str(out / "receipt.json")
        try:
            print(overall.upper() + " · " + receipt)
        except UnicodeEncodeError:
            # A limited terminal encoding must not change the saved verdict.
            print(overall.upper() + " - " + ascii(receipt))
        return 0 if overall == "pass" else 1
    except (OSError, ValueError, RecursionError) as error:
        print("shipreceipt: " + str(error), file=sys.stderr)
        return 2
