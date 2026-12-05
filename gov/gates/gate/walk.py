import os
import urllib.request
from pathlib import Path

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv"}


def is_url(target):
    return target.startswith(("http://", "https://"))


def _is_binary(path):
    with open(path, "rb") as f:
        return b"\0" in f.read(8192)


def iter_files(target):
    root = Path(target)
    if root.is_file():
        yield root
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if not _is_binary(path):
                yield path


def iter_lines(target):
    """Yield (path, lineno, line) for every text line under a path, or in the body of a URL."""
    if is_url(target):
        with urllib.request.urlopen(target, timeout=30) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        for n, line in enumerate(body.splitlines(), 1):
            yield target, n, line
        return
    for path in iter_files(target):
        with open(path, encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f, 1):
                yield str(path), n, line.rstrip("\n")
