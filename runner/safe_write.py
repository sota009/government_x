"""Validate untrusted file output and write it safely under app/.

Two layers:
  1. validate_plan: pure checks on the paths and contents the model returned.
  2. write_plan: writes with directory file descriptors and O_NOFOLLOW so a
     symlink anywhere on the path is refused instead of followed.
"""

import os
import re
import secrets
import stat

from .errors import UnsafeOutput

APP_DIR = "app"
ALLOWED_EXTENSIONS = (".html", ".css", ".js", ".json", ".svg", ".txt")
MAX_FILES = 30
MAX_FILE_BYTES = 200_000
MAX_TOTAL_BYTES = 1_000_000
MAX_DEPTH = 4  # components below app/

# Lowercase ASCII only: no case collisions on macOS, no Unicode look-alikes,
# no leading dot (so no .git, .github, .htaccess, .gitattributes).
_COMPONENT = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def validate_path(path):
    """Return the normalized relative path or raise UnsafeOutput."""
    if not isinstance(path, str) or not path:
        raise UnsafeOutput("path が文字列ではありません", [repr(path)[:80]])
    shown = repr(path)[:120]
    if "\x00" in path or "\\" in path or path.startswith("/") or ":" in path:
        raise UnsafeOutput("絶対パスや不正な文字を含む path です", [shown])
    parts = path.split("/")
    if parts[0] != APP_DIR or len(parts) < 2:
        raise UnsafeOutput("app/ の外への書き込みは許可されていません", [shown])
    if len(parts) - 1 > MAX_DEPTH:
        raise UnsafeOutput("path の階層が深すぎます", [shown])
    for part in parts[1:]:
        if not _COMPONENT.match(part) or ".." in part or part.endswith("."):
            raise UnsafeOutput("許可されていないファイル名です", [shown])
    if not parts[-1].endswith(ALLOWED_EXTENSIONS):
        raise UnsafeOutput(
            "許可されていない拡張子です（%s のみ）" % " ".join(ALLOWED_EXTENSIONS), [shown]
        )
    return "/".join(parts)


def validate_plan(files):
    """files: untrusted list of {path, content}. Returns [(path, bytes)]."""
    if not isinstance(files, list) or not files:
        raise UnsafeOutput("files が空か配列ではありません")
    if len(files) > MAX_FILES:
        raise UnsafeOutput(f"ファイル数が多すぎます（上限 {MAX_FILES}）")
    plan = []
    seen = set()
    total = 0
    for entry in files:
        if not isinstance(entry, dict) or set(entry) != {"path", "content"}:
            raise UnsafeOutput("files の要素は path と content だけを持つ必要があります")
        path = validate_path(entry["path"])
        if path in seen:
            raise UnsafeOutput("同じ path が複数あります", [path])
        seen.add(path)
        content = entry["content"]
        if not isinstance(content, str):
            raise UnsafeOutput("content が文字列ではありません", [path])
        if "\x00" in content:
            raise UnsafeOutput("content に NUL 文字があります", [path])
        try:
            data = content.encode("utf-8")
        except UnicodeEncodeError:
            raise UnsafeOutput("content が UTF-8 にできません", [path]) from None
        if len(data) > MAX_FILE_BYTES:
            raise UnsafeOutput(f"ファイルが大きすぎます（上限 {MAX_FILE_BYTES} バイト）", [path])
        total += len(data)
        plan.append((path, data))
    if total > MAX_TOTAL_BYTES:
        raise UnsafeOutput(f"合計サイズが大きすぎます（上限 {MAX_TOTAL_BYTES} バイト）")
    # A file may not also be used as a directory by another entry.
    for path in seen:
        parent = path.rsplit("/", 1)[0]
        while parent != APP_DIR:
            if parent in seen:
                raise UnsafeOutput("ファイルとディレクトリが衝突しています", [path])
            parent = parent.rsplit("/", 1)[0]
    return sorted(plan)


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


def _open_dir(name, parent_fd, create):
    """Open a child directory without following symlinks."""
    if create:
        try:
            os.mkdir(name, 0o755, dir_fd=parent_fd)
        except FileExistsError:
            pass
    try:
        return os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        raise UnsafeOutput(
            "ディレクトリがシンボリックリンクか通常のディレクトリではありません",
            [f"{name}: {exc.strerror}"],
        ) from None


def _write_one(dir_fd, name, data):
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        st = None
    if st is not None:
        if not stat.S_ISREG(st.st_mode):
            raise UnsafeOutput("書き込み先が通常ファイルではありません", [name])
        if st.st_nlink != 1:
            raise UnsafeOutput("書き込み先がハードリンクされています", [name])
    tmp = ".factory-tmp-" + secrets.token_hex(8)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(tmp, flags, 0o644, dir_fd=dir_fd)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o644, dir_fd=dir_fd, follow_symlinks=False)
        # rename(2) replaces the directory entry itself; it never follows a link.
        os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=dir_fd)
        except OSError:
            pass
        raise


def write_plan(root, plan):
    """Write a validated plan below `root`/app. Returns the written paths."""
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    opened = [root_fd]
    try:
        for path, data in plan:
            parts = validate_path(path).split("/")
            fd = root_fd
            for part in parts[:-1]:
                fd = _open_dir(part, fd, create=True)
                opened.append(fd)
            _write_one(fd, parts[-1], data)
            while len(opened) > 1:
                os.close(opened.pop())
    finally:
        for fd in opened:
            os.close(fd)
    return [path for path, _ in plan]


def audit_tree(root):
    """Refuse symlinks, special files and hardlinks anywhere below app/."""
    base = os.path.join(root, APP_DIR)
    st = os.lstat(base)
    if not stat.S_ISDIR(st.st_mode):
        raise UnsafeOutput("app がディレクトリではありません")
    problems = []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        for name in dirnames + filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root)
            st = os.lstat(full)
            if stat.S_ISLNK(st.st_mode):
                problems.append(f"{rel}: シンボリックリンク")
            elif stat.S_ISDIR(st.st_mode):
                continue
            elif not stat.S_ISREG(st.st_mode):
                problems.append(f"{rel}: 通常ファイルではない")
            elif st.st_nlink != 1:
                problems.append(f"{rel}: ハードリンク")
    if problems:
        raise UnsafeOutput("app/ に安全でないファイルがあります", problems)
