"""Local verification of a candidate tree before the factory publishes it.

The runner and the repair loop call run() on the tree they are about to push.
The checks are this checkout's own (trusted) code; nothing in the issue, the
model output or the candidate chooses which checks run or how.

  1. Checks that only read files, in this process: repository hygiene and the
     publishability of app/. They run for every candidate.
  2. `python3 -m ci.checks all --root <candidate>` in a child process, whenever
     the candidate is this factory's repository. That is the command GitHub
     Actions runs, so a failure is found before the push; Actions still checks
     the same SHA independently afterwards.

Step 2 is mandatory for a candidate of this repository, whatever it changes:
without the pinned ruff/mypy the gate fails and names the bootstrap command,
and a run only counts when every one of its checks reports `pass` with nothing
left out. The verdict is read from the report file that the child writes
(`--report`, in a directory only the gate and that child know), never from its
standard output: the tests it runs print results of their own there, failing
examples included. A report that is missing, unreadable, or names a check
twice or not at all is a failure. A candidate is this repository when it carries any of the marker
files or shares this checkout's first commit, so removing one file cannot turn
the full run off. Only a tree that is genuinely something else (the small
repositories used by tests and offline demonstrations) gets step 1 alone, and
then step 2 is listed in `not_run`, never as passed.

Step 2 executes the candidate's tests. For an app/-only candidate everything
outside app/ is a commit of the main branch, and the child gets no
credentials: a scrubbed environment and an empty HOME. A gate never starts
another full run from inside one: that is a failure, not a skip.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import policy as policy_mod
from . import static_check
from .checks import APP_CHECKS, CHECKS
from .common import Finding, has_factory_marker, repo_root

FULL_CHECK = "ci.checks all"
FULL_TIMEOUT = 1800
REQUIRED_CHECKS = [name for name, _ in CHECKS.values()]
# Set only by this module for its child process; it can make a nested gate fail, never pass.
_DEPTH_ENV = "FACTORY_GATE_ACTIVE"
# The code that judges a candidate before a push: the checks, and the runner's fixed tests that call the gate.
REVISION_SOURCES = ("ci", "runner/checks.py", "runner/service_contract.py",
                    # ci-gov: its own code, the pack's gates and contracts it applies, the runtime it observes
                    "gov_gate", "gov/gates", "gov/adapter", "gov/capabilities", "gov/profile", "gov_api")
_ENV_PASS = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "TERM",
             # The operator's choice of browser for runner/gov_output_ui.py: a path, not a credential. The child's HOME
             # is empty, so a browser in the user's cache is only reachable through this.
             "GOV_OUTPUT_UI_BROWSER")


@dataclass
class GateResult:
    scope: str | None
    findings: list[str] = field(default_factory=list)
    ran: list[str] = field(default_factory=list)
    not_run: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.findings


def revision(root: Path | None = None) -> str:
    """Fingerprint of the local checks in this checkout ("" when they cannot be read).

    It changes when any file that decides a local verdict changes (tests and documents excluded).
    The factory uses it to tell a verdict of an earlier version of the checks from one of this version."""
    root = repo_root() if root is None else root
    digest = hashlib.sha256()
    try:
        files = []
        for source in REVISION_SOURCES:
            path = root / source
            found = [path] if path.is_file() else [
                f for f in path.rglob("*") if f.is_file() and f.suffix != ".md"
                and not {"tests", "__pycache__"} & set(f.relative_to(path).parts)]
            if not found:
                return ""
            files += found
        for f in sorted(files):
            digest.update(f.relative_to(root).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    except OSError:
        return ""
    return digest.hexdigest()[:12]


def child_env(home: str, environ: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for the full run: no tokens, no user configuration."""
    source = os.environ if environ is None else environ
    env = {k: v for k, v in source.items() if k in _ENV_PASS}
    env.update(HOME=home, PYTHONDONTWRITEBYTECODE="1")
    env[_DEPTH_ENV] = "1"
    return env


def parse_report(text: str) -> list[dict[str, Any]] | None:
    """The results in the report file of one `ci.checks all`, or None when it is not such a report."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("type") != "check_report" or not isinstance(data.get("results"), list):
        return None
    if not all(isinstance(r, dict) and isinstance(r.get("check"), str) for r in data["results"]):
        return None
    return list(data["results"])


def judge_full(code: int, report: str) -> list[str]:
    """Findings of one full run; empty only when every required check demonstrably passed.

    `report` is the content of the report file. Each required check must be in it exactly once:
    a second entry for a check is refused rather than letting either one decide."""
    results = parse_report(report)
    if results is None:
        return [f"[error] gate/full-check {FULL_CHECK} の結果を読めません（終了コード {code}）"]
    out = []
    for data in results:
        for f in data.get("findings") or []:
            if isinstance(f, dict) and f.get("level") == "error":
                out.append(Finding(str(f.get("check")), str(f.get("rule")), str(f.get("message")),
                                   str(f.get("path") or ""), int(f.get("line") or 0)).render())
    names = [data["check"] for data in results]
    for name in dict.fromkeys(names):
        if name not in REQUIRED_CHECKS:
            out.append(f"[error] gate/full-check {name} は必須の検査ではありません")
    for name in dict.fromkeys(REQUIRED_CHECKS):
        if names.count(name) != REQUIRED_CHECKS.count(name):
            out.append(f"[error] gate/full-check {name} の結果が {names.count(name)} 件あります"
                       if name in names else f"[error] gate/full-check {name} の結果がありません")
            continue
        data = results[names.index(name)]
        if data.get("status") != "pass" or data.get("errors") != 0:
            out.append(f"[error] gate/full-check {name} は合格していません（status={data.get('status')}）")
        for note in data.get("notes") or []:
            if str(note).startswith("NOT RUN"):
                out.append(f"[error] gate/not-run {name}: {note}")
    if code != 0 and not out:
        out.append(f"[error] gate/full-check {FULL_CHECK} が終了コード {code} で失敗しました")
    return list(dict.fromkeys(out))


def run_full(root: Path) -> tuple[int, str]:
    """(exit code, report) of the full check against `root`, run from this checkout.

    The report is the file the child wrote; "" when it wrote none. Its directory is not the child's
    HOME or working directory and is in no environment variable, so the tests it starts are not told it."""
    with tempfile.TemporaryDirectory(prefix="factory-gate-home-") as home, \
            tempfile.TemporaryDirectory(prefix="factory-gate-report-") as out:
        report = Path(out) / "report.json"
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "ci.checks", "all", "--root", str(root), "--report", str(report)],
                cwd=repo_root(), env=child_env(home), capture_output=True, text=True, timeout=FULL_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            return 124, ""
        try:
            return proc.returncode, report.read_text(encoding="utf-8")
        except (OSError, ValueError):
            return proc.returncode, ""


def _git(cwd: Path, *args: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    return proc.returncode, proc.stdout


def is_factory_repository(root: Path) -> bool:
    """True when the candidate is this repository: by a marker file, or by sharing this checkout's first commit."""
    if has_factory_marker(root):
        return True
    code, firsts = _git(repo_root(), "rev-list", "--max-parents=0", "HEAD")
    if code != 0:
        return False
    return any(_git(root, "merge-base", "--is-ancestor", sha, "HEAD")[0] == 0 for sha in firsts.split())


def run(root: str | Path, changed_paths: list[str]) -> GateResult:
    """Verify the candidate tree at `root`, of which `changed_paths` differ from its base."""
    root = Path(root).resolve()
    policy = policy_mod.load()
    scope = policy.scope_of(list(changed_paths))
    result = GateResult(scope)
    if scope is None:
        result.findings.append("[error] gate/scope 変更が 1 つの対象に収まっていません（app/ とその外にまたがるか、空）")
        return result

    for name, fn in APP_CHECKS:
        findings, notes = fn(root)
        result.findings += [f.render() for f in findings if f.level == "error"]
        if any(n.startswith("NOT RUN") for n in notes):
            result.not_run.append(f"{name}: " + "; ".join(notes))
        else:
            result.ran.append(name)
    if result.findings:
        return result

    if not is_factory_repository(root):
        if scope != "app":
            result.findings.append(f"[error] gate/full-check {FULL_CHECK}: 候補のツリーはこのファクトリーのリポジトリではありません")
        else:
            result.not_run.append(f"{FULL_CHECK}: 候補のツリーはこのファクトリーのリポジトリではありません")
        return result
    if os.environ.get(_DEPTH_ENV):
        result.findings.append(f"[error] gate/recursive {FULL_CHECK} の実行中に、別の {FULL_CHECK} は始めません")
        return result
    problems = static_check.toolchain_problems()
    if problems:  # fail closed: without the pinned tools nothing of this repository is published
        result.findings += [f"[error] gate/{rule} {message}" for rule, message in problems]
        return result
    result.findings += judge_full(*run_full(root))
    if result.ok:
        result.ran += REQUIRED_CHECKS
    return result
