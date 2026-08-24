#!/usr/bin/env python3
"""Получить воспроизводимую привязку стандарта к состоянию Git-проекта."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=check,
    )


def source_snapshot(repo: Path) -> dict[str, object]:
    repo = repo.resolve()
    probe = _git(repo, "rev-parse", "--is-inside-work-tree", check=False)
    if probe.returncode != 0:
        return {"git_sha": None, "dirty": None, "working_tree_sha256": None}
    root = Path(_git(repo, "rev-parse", "--show-toplevel").stdout.decode("utf-8").strip()).resolve()
    head = _git(root, "rev-parse", "HEAD").stdout.decode("ascii").strip()
    status_bytes = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all").stdout
    if not status_bytes:
        return {"git_sha": head, "dirty": False, "working_tree_sha256": None}

    digest = hashlib.sha256()
    digest.update(b"WAYFINDER-WORKING-TREE-V1\0")
    digest.update(head.encode("ascii") + b"\0")
    digest.update(_git(root, "diff", "--binary", "HEAD", "--").stdout)
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z").stdout
    names = sorted(name for name in untracked.split(b"\0") if name)
    for encoded_name in names:
        relative = encoded_name.decode("utf-8", errors="surrogateescape")
        path = root / relative
        mode = path.lstat().st_mode
        digest.update(b"\0UNTRACKED\0" + encoded_name + b"\0")
        if stat.S_ISLNK(mode):
            digest.update(b"SYMLINK\0" + os.readlink(path).encode("utf-8", errors="surrogateescape"))
        elif stat.S_ISREG(mode):
            digest.update(b"FILE\0" + path.read_bytes())
        else:
            digest.update(f"MODE:{mode}".encode("ascii"))
    return {"git_sha": head, "dirty": True, "working_tree_sha256": digest.hexdigest()}


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Получить source для манифеста Wayfinder Mini")
    parser.add_argument("repo", nargs="?", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        result = source_snapshot(args.repo)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
