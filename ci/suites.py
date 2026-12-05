"""Unit and end-to-end suite runners (unittest discovery, standard library only)."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from .common import LINT_EXCLUDED_DIRS, Finding

def _ensure_unit_requirements(root: Path) -> list[str]:
    """Install ci/requirements-unit.txt when ward pipeline tests need PyYAML."""
    req = root / "ci" / "requirements-unit.txt"
    if not req.is_file():
        return []
    try:
        import yaml  # noqa: F401
    except ImportError:
        pass
    else:
        return []
    proc = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", str(req)],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-500:]
        return [f"pip install -r ci/requirements-unit.txt failed: {tail or proc.returncode}"]
    return []

# A component directory that exists must ship tests; this ratchets as tracks land.
COMPONENTS = ("intake", "runner", "repair", "reviewer", "deploy", "ci")
E2E_DIR = "e2e"
# The end-to-end case must actually execute once both ends of the pipeline exist.
E2E_PIPELINE = ("intake", "runner")

_RAN = re.compile(r"^Ran (\d+) tests? in", re.M)
_SKIPPED = re.compile(r"skipped=(\d+)")


def discover_test_dirs(root: Path) -> list[str]:
    dirs = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith(".") or child.name in LINT_EXCLUDED_DIRS:
            continue
        if child.name == E2E_DIR:
            continue
        if (child / "tests").is_dir():
            dirs.append(f"{child.name}/tests")
    return dirs


def run_suite(root: Path, rel_dir: str, check: str) -> tuple[list[Finding], int, int]:
    """Run one discovery; returns (findings, tests_run, skipped). Zero tests is a failure."""
    start = root / rel_dir
    cmd = [sys.executable, "-m", "unittest", "discover", "-s", rel_dir, "-p", "test*.py"]
    if (start / "__init__.py").exists():
        cmd += ["-t", "."]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        return [Finding(check, "suite-timeout", "suite exceeded 900s", rel_dir)], 0, 0
    # unittest reports on stderr; take its final summary so test output cannot be mistaken for it.
    output = proc.stderr
    counts = _RAN.findall(output)
    ran = int(counts[-1]) if counts else 0
    tail = output[output.rfind("\nRan "):] if counts else ""
    s = _SKIPPED.search(tail)
    skipped = int(s.group(1)) if s else 0
    print(f"--- {rel_dir}: exit {proc.returncode}, ran {ran}, skipped {skipped} ---")
    print((proc.stdout.strip()[-2000:] + "\n" + output.strip()[-6000:]).strip())
    findings = []
    if proc.returncode == 5 or (proc.returncode == 0 and ran == 0):
        findings.append(Finding(check, "suite-empty", "no tests were run (empty suites are not a pass)", rel_dir))
    elif proc.returncode != 0:
        failed = re.findall(r"^(?:FAIL|ERROR): (\S+) \(([^)]*)\)", output, re.M)
        names = list(dict.fromkeys(where if where.endswith(name) else f"{where}.{name}" for name, where in failed))
        detail = ", ".join(names[:10])
        findings.append(Finding(check, "suite-failed",
                                f"unittest exit {proc.returncode}" + (f": {detail}" if detail else ""), rel_dir))
    return findings, ran, skipped


def run_unit(root: Path) -> tuple[list[Finding], list[str]]:
    check = "ci-unit"
    findings: list[Finding] = []
    notes: list[str] = []
    for msg in _ensure_unit_requirements(root):
        findings.append(Finding(check, "unit-deps", msg, "ci/requirements-unit.txt"))
    dirs = discover_test_dirs(root)
    for comp in COMPONENTS:
        if (root / comp).is_dir() and f"{comp}/tests" not in dirs:
            findings.append(Finding(check, "tests-missing", f"component '{comp}' has no tests/ directory", comp))
    total = 0
    for rel in dirs:
        got, ran, _ = run_suite(root, rel, check)
        findings += got
        total += ran
        notes.append(f"{rel}: {ran} tests")
    if not dirs:
        findings.append(Finding(check, "tests-missing", "no <component>/tests directory found"))
    notes.append(f"total: {total} tests in {len(dirs)} suites")
    return findings, notes


def run_e2e(root: Path) -> tuple[list[Finding], list[str]]:
    """Run e2e/. It ships with the checks, so it is always present; its pipeline case
    skips itself until both ends of the pipeline are in the tree."""
    check = "ci-e2e"
    if not (root / E2E_DIR).is_dir():
        return [Finding(check, "e2e-missing", f"{E2E_DIR}/ is missing", E2E_DIR)], []
    findings, ran, skipped = run_suite(root, E2E_DIR, check)
    pipeline_present = all((root / c).is_dir() for c in E2E_PIPELINE)
    executed = ran - skipped
    notes = [f"{E2E_DIR}: {executed} executed, {skipped} skipped"]
    if pipeline_present and not findings and (skipped or executed == 0):
        findings.append(Finding(check, "e2e-skipped",
                                f"{' and '.join(E2E_PIPELINE)} exist but the end-to-end case did not run", E2E_DIR))
    elif not pipeline_present:
        missing = [c for c in E2E_PIPELINE if not (root / c).is_dir()]
        notes.append(f"NOT RUN: pipeline incomplete (missing: {', '.join(missing)}); "
                     "this is not evidence that an end-to-end case passed")
        findings = [f for f in findings if f.rule != "suite-empty"]
    return findings, notes
