"""Static checks: Python syntax, ruff, mypy, repo hygiene, workflow policy."""
from __future__ import annotations

import ast
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

from .common import DEV_NOTES_DIR, LINT_EXCLUDED_DIRS, SECRET_PATTERNS, Finding, read_text, tracked_files

CHECK = "ci-static"

_PR_TRIGGER = re.compile(r"(?<![\w.])pull_request(?:_review(?:_comment)?)?(?![\w.])")
_PRT_TRIGGER = re.compile(r"(?<![\w.])pull_request_target(?![\w.])")
_USES = re.compile(r"^\s*-?\s*uses:\s*['\"]?([^\s'\"#]+)")
_WRITE_PERM = re.compile(r"^\s*[\w-]+:\s*write\s*$|^\s*permissions:\s*write-all\s*$")
_PRT_FORBIDDEN = ("head.sha", "head.ref", "head_ref", "refs/pull/", "merge_commit_sha")


def _top(path: str) -> str:
    return path.split("/", 1)[0]


def _is_test_path(path: str) -> bool:
    return "tests" in path.split("/")[:-1] or path.startswith("e2e/")


def python_targets(files: list[str]) -> list[str]:
    return [f for f in files if f.endswith(".py") and _top(f) not in LINT_EXCLUDED_DIRS]


def check_syntax(root: Path, py_files: list[str]) -> list[Finding]:
    out = []
    for rel in py_files:
        try:
            ast.parse((root / rel).read_bytes(), filename=rel)
        except SyntaxError as exc:
            out.append(Finding(CHECK, "py-syntax", exc.msg or "syntax error", rel, exc.lineno or 0))
        except ValueError as exc:
            out.append(Finding(CHECK, "py-syntax", str(exc), rel))
    return out


def check_hygiene(root: Path, files: list[str]) -> list[Finding]:
    """Repo-wide: no references to the development notes, no credential-shaped strings."""
    out = []
    compiled = [(name, re.compile(rx)) for name, rx in SECRET_PATTERNS]
    for rel in files:
        if _top(rel) == DEV_NOTES_DIR:
            continue
        text = read_text(root / rel)
        if text is None:
            continue
        for no, line in enumerate(text.splitlines(), 1):
            if DEV_NOTES_DIR in line:
                out.append(Finding(CHECK, "dev-notes-reference",
                                   "deliverables must not reference the development notes directory", rel, no))
            for name, rx in compiled:
                # Tests may carry fictional credential-shaped samples; everything else may not.
                if not _is_test_path(rel) and rx.search(line):
                    out.append(Finding(CHECK, "secret-" + name, "credential-shaped string committed", rel, no))
    return out


def lint_workflow(rel: str, text: str) -> list[Finding]:
    """Policy for GitHub Actions workflows; text based, deliberately conservative."""
    out: list[Finding] = []
    lines = [(no, ln) for no, ln in enumerate(text.splitlines(), 1) if not ln.lstrip().startswith("#")]
    body = "\n".join(ln for _, ln in lines)
    has_pr = bool(_PR_TRIGGER.search(body))
    has_prt = bool(_PRT_TRIGGER.search(body))
    has_top_permissions = any(re.match(r"permissions:", ln) for _, ln in lines)

    for no, ln in lines:
        m = _USES.match(ln)
        if m and not m.group(1).startswith("./"):
            if not re.search(r"@[0-9a-f]{40}$", m.group(1)):
                out.append(Finding(CHECK, "workflow-unpinned-action",
                                   f"pin '{m.group(1)}' to a full commit SHA", rel, no))
    if not has_top_permissions:
        level = "error" if (has_pr or has_prt) else "warning"
        out.append(Finding(CHECK, "workflow-permissions",
                           "declare top-level 'permissions:' (least privilege)", rel, level=level))
    if has_pr or has_prt:
        kind = "pull_request_target" if has_prt else "pull_request"
        for no, ln in lines:
            if "secrets." in ln or "secrets[" in ln:
                out.append(Finding(CHECK, "workflow-pr-secrets",
                                   f"{kind}-triggered workflow must not use secrets", rel, no))
            if _WRITE_PERM.match(ln) or re.search(r"\bid-token\s*:", ln):
                out.append(Finding(CHECK, "workflow-pr-write",
                                   f"{kind}-triggered workflow must stay read-only", rel, no))
    if has_prt:
        for no, ln in lines:
            for bad in _PRT_FORBIDDEN:
                if bad in ln:
                    out.append(Finding(CHECK, "workflow-prt-untrusted-ref",
                                       f"pull_request_target workflow must not touch PR code ('{bad}')", rel, no))
    return out


def check_workflows(root: Path, files: list[str]) -> list[Finding]:
    out = []
    for rel in files:
        if rel.startswith(".github/workflows/") and rel.endswith((".yml", ".yaml")):
            out.extend(lint_workflow(rel, read_text(root / rel) or ""))
    return out


def _tool_available(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def run_tool(root: Path, module: str, args: list[str], rule: str) -> list[Finding]:
    env = dict(os.environ, MYPYPATH=str(root))
    proc = subprocess.run([sys.executable, "-m", module, *args], cwd=root, env=env, capture_output=True, text=True)
    if proc.returncode == 0:
        return []
    output = (proc.stdout + proc.stderr).strip()
    out = []
    for line in output.splitlines():
        m = re.match(r"^([^\s:][^:]*):(\d+):(?:\d+:)?\s*(.*)$", line)
        if m and "note:" not in m.group(3)[:6]:
            out.append(Finding(CHECK, rule, m.group(3), m.group(1), int(m.group(2))))
    if not out:
        out.append(Finding(CHECK, rule, f"{module} exited {proc.returncode}: {output[-800:]}"))
    return out


def run(root: Path, require_tools: bool | None = None) -> tuple[list[Finding], list[str]]:
    if require_tools is None:
        require_tools = os.environ.get("CI") == "true"
    files = tracked_files(root)
    py_files = python_targets(files)
    notes: list[str] = [f"{len(py_files)} python files, {len(files)} files total"]
    findings = check_syntax(root, py_files)
    findings += check_hygiene(root, files)
    findings += check_workflows(root, files)
    syntax_ok = not any(f.rule == "py-syntax" for f in findings)
    config = Path(__file__).resolve().parent
    typed = [f for f in py_files if not _is_test_path(f)]
    tools = (
        ("ruff", ["check", "--config", str(config / "ruff.toml"), "--output-format", "concise", "--no-cache"],
         py_files),
        ("mypy", ["--config-file", str(config / "mypy.ini"), "--no-incremental"], typed),
    )
    for module, args, targets in tools:
        if not targets or not syntax_ok:
            continue
        if _tool_available(module):
            findings += run_tool(root, module, [*args, *targets], module)
        elif require_tools:
            findings.append(Finding(CHECK, module + "-missing",
                                    f"{module} is required here: pip install -r ci/requirements-ci.txt"))
        else:
            notes.append(f"{module} not installed locally; skipped (CI runs it)")
    return findings, notes
