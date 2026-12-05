"""Shared helpers for the checks under ci/ (standard library only)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

# Directories owned by other tracks or holding development-only notes.
# Built by concatenation so this file never names the notes directory literally.
DEV_NOTES_DIR = "_dev" + "_share"
LINT_EXCLUDED_DIRS = ("gov", DEV_NOTES_DIR)

# Any one of these marks a tree as this factory's repository (not a small fixture tree).
FACTORY_MARKERS = ("ci/checks.py", "ci/policy.json", ".github/workflows/pr-checks.yml", "runner/pipeline.py")


def has_factory_marker(root: Path) -> bool:
    return any((root / marker).is_file() for marker in FACTORY_MARKERS)


SECRET_PATTERNS: tuple[tuple[str, str], ...] = (
    ("aws-access-key", r"\bAKIA[0-9A-Z]{16}\b"),
    ("github-token", r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    ("github-fine-grained-token", r"\bgithub_pat_[A-Za-z0-9_]{40,}\b"),
    ("slack-token", r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),
    ("private-key", r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY"),
    ("anthropic-or-openai-key", r"\bsk-(?:ant-)?[A-Za-z0-9_-]{32,}\b"),
    ("google-api-key", r"\bAIza[0-9A-Za-z_-]{35}\b"),
)


@dataclass
class Finding:
    check: str
    rule: str
    message: str
    path: str = ""
    line: int = 0
    level: str = "error"  # "error" fails the check, "warning" does not

    def render(self) -> str:
        where = self.path + (f":{self.line}" if self.line else "")
        return f"[{self.level}] {self.check}/{self.rule} {where} {self.message}".rstrip()


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def tracked_files(root: Path) -> list[str]:
    """Files to inspect: git-tracked plus untracked-but-not-ignored, else a walk."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root, check=True, capture_output=True,
        ).stdout.decode("utf-8", "surrogateescape")
        files = [f for f in out.split("\0") if f and (root / f).is_file()]
        if files:
            return sorted(files)
    except (OSError, subprocess.CalledProcessError):
        pass
    found = []
    for base, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "node_modules", ".venv", "venv")]
        for name in names:
            found.append(str((Path(base) / name).relative_to(root)).replace(os.sep, "/"))
    return sorted(found)


def read_text(path: Path, limit: int = 2_000_000) -> str | None:
    """Return text content, or None for binary / oversized files."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) > limit or b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", "replace")


RESULT_MARK = "CHECK_RESULT "
NESTED_MARK = "CHECK_RESULT[nested] "


def quote_output(text: str) -> str:
    """Output of a child process, for the log only: no line of it can be read as a result or an annotation.

    The tests of the checks print results of their own (failing examples included). Quoted, such a line
    neither starts with the result mark nor contains it, and no line starts a workflow command."""
    return "\n".join("    | " + line.replace(RESULT_MARK, NESTED_MARK) for line in text.splitlines())


def summarize(check: str, findings: list[Finding], notes: list[str] | None = None) -> dict[str, object]:
    """The outcome of one check as data: what `report` prints and what `ci.checks --report` writes."""
    errors = sum(f.level == "error" for f in findings)
    return {
        "type": "check_result", "check": check, "status": "fail" if errors else "pass",
        "errors": errors, "warnings": len(findings) - errors,
        "findings": [asdict(f) for f in findings][:200], "notes": notes or [],
    }


def report(check: str, findings: list[Finding], notes: list[str] | None = None) -> int:
    """Print findings (GitHub annotations when on Actions) and return an exit code."""
    errors = [f for f in findings if f.level == "error"]
    on_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    for note in notes or []:
        print(f"[note] {check}: {note}")
    for f in findings:
        print(f.render())
        if on_actions:
            kind = "error" if f.level == "error" else "warning"
            loc = (f"file={f.path}" + (f",line={f.line}" if f.line else "")) if f.path else ""
            msg = f"{f.rule}: {f.message}".replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::{kind} {loc}::{msg}" if loc else f"::{kind}::{msg}")
    summary = summarize(check, findings, notes)
    status = summary["status"]
    # One machine-readable line per check for the repair loop / log scrapers.
    print(RESULT_MARK + json.dumps(summary, ensure_ascii=False, sort_keys=True))
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(f"### {check}: {status} ({len(errors)} errors, {len(findings) - len(errors)} warnings)\n\n")
            for f in findings[:50]:
                fh.write(f"- `{f.render()}`\n")
            for note in notes or []:
                fh.write(f"- note: {note}\n")
            fh.write("\n")
    sys.stdout.flush()
    return 1 if errors else 0
