"""Observe a trusted local Git worktree without fetching or refreshing the index."""
import os
import re
import subprocess
import threading
from pathlib import Path

OID = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})")
MAX_OUTPUT = 4 * 1024 * 1024


def _git(path, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
               GIT_ALLOW_PROTOCOL="", GIT_NO_REPLACE_OBJECTS="1",
               GIT_CEILING_DIRECTORIES=str(path.parent), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull)
    command = ["git", "-C", str(path), "-c", "core.fsmonitor=false",
               "-c", "core.untrackedCache=false", "-c", "core.hooksPath=" + os.devnull,
               *args]
    try:
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=env) as process:
            timer = threading.Timer(8, process.kill)
            timer.daemon = True
            timer.start()
            try:
                output = process.stdout.read(MAX_OUTPUT + 1)
                if len(output) > MAX_OUTPUT:
                    process.kill()
                    return None
                return output if process.wait() == 0 else None
            finally:
                timer.cancel()
    except (OSError, subprocess.SubprocessError):
        return None


def _oid(value):
    if value and OID.fullmatch(value.strip()):
        return value.strip().decode("ascii")
    return None


def observe(repo: Path):
    path = repo.resolve()
    if not path.is_dir():
        raise ValueError("--repo must be an existing Git worktree directory")
    head = _oid(_git(path, "rev-parse", "--verify", "HEAD^{commit}"))
    if head is None:
        return {"sha": None, "tree": None, "dirty": None}
    tree = _oid(_git(path, "rev-parse", "--verify", head + "^{tree}"))
    # A local clean filter is executable configuration. Leave cleanliness unknown
    # when one is present. No user/system Git config or filesystem monitor is used.
    filters = _git(path, "config", "--list", "--name-only", "-z", "--includes")
    dirty = None
    if filters is not None and not any(key.startswith(b"filter.") for key in filters.split(b"\0")):
        listing = _git(path, "ls-files", "-v", "-z")
        # Changed files with assume-unchanged or skip-worktree bits can be hidden by status.
        opaque = listing is None or any(row[:1].islower() or row.startswith((b"S ", b"s "))
                                          for row in (listing or b"").split(b"\0"))
        # A submodule's private config may use filters. Do not run commands in nested repositories.
        entries = _git(path, "ls-files", "--stage", "-z")
        submodules = entries is None or any(row.startswith(b"160000 ")
                                            for row in (entries or b"").split(b"\0"))
        status = _git(path, "status", "--porcelain=v1", "-z", "--untracked-files=normal",
                      "--ignore-submodules=all")
        if status is not None:
            dirty = True if status else (None if opaque or submodules else False)
    if head != _oid(_git(path, "rev-parse", "--verify", "HEAD^{commit}")):
        return {"sha": None, "tree": None, "dirty": None}
    return {"sha": head, "tree": tree, "dirty": dirty}
