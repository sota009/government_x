from __future__ import annotations

import subprocess
import tarfile
from io import BytesIO
from pathlib import Path


class GitRefError(RuntimeError):
    pass


def _run(repo: Path, *args: str) -> str:
    cmd = ["git", "-C", str(repo), *args]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise GitRefError(p.stderr.strip() or p.stdout.strip() or "git failed")
    return p.stdout.strip()


def resolve_ref(repo: Path, ref: str) -> str:
    return _run(repo.resolve(), "rev-parse", "--verify", ref)


def diff_name_only(repo: Path, base: str, ref: str) -> set[str]:
    try:
        out = _run(repo, "diff", "--name-only", f"{base}...{ref}")
    except GitRefError:
        out = _run(repo, "diff", "--name-only", base, ref)
    return {line.strip() for line in out.splitlines() if line.strip()}


def export_ref(repo: Path, ref: str, dest: Path, app_dir: str = "") -> Path:
    """Materialize tree at ref into dest using git archive (does not touch working tree)."""
    repo = repo.resolve()
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    sha = resolve_ref(repo, ref)
    prefix = f"{app_dir.strip('/')}/" if app_dir else ""
    p = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", sha, *( [prefix.rstrip("/")] if prefix else [] )],
        capture_output=True,
    )
    if p.returncode != 0 and prefix:
        p = subprocess.run(
            ["git", "-C", str(repo), "archive", "--format=tar", sha],
            capture_output=True,
        )
        if p.returncode != 0:
            raise GitRefError(p.stderr.decode() or "git archive failed")
        with tarfile.open(fileobj=BytesIO(p.stdout), mode="r:") as tf:
            tf.extractall(dest)
        sub = dest / app_dir.strip("/")
        if not sub.is_dir():
            raise GitRefError(f"app_dir {app_dir!r} not found at ref {ref}")
        return sub
    if p.returncode != 0:
        raise GitRefError(p.stderr.decode() or "git archive failed")
    with tarfile.open(fileobj=BytesIO(p.stdout), mode="r:") as tf:
        tf.extractall(dest)
    if prefix:
        return dest / prefix.rstrip("/")
    return dest


def scope_findings(findings: list[dict], changed: set[str], app_dir: str = "") -> list[dict]:
    if not changed:
        return findings
    prefix = f"{app_dir.strip('/')}/" if app_dir else ""

    def _match(path: str) -> bool:
        p = path.replace("\\", "/")
        if prefix and p.startswith(prefix):
            p = p[len(prefix) :]
        base = p.split(":")[0] if ":" in p else p
        if base in changed:
            return True
        return any(base.endswith(c) or c.endswith(base) for c in changed)

    return [f for f in findings if _match(str(f.get("path", "")))]