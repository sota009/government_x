import json
import shlex
import subprocess
import tempfile
from pathlib import Path

from .result import Finding

HIDDEN_FIXTURES = Path("gov/fixtures/hidden")
TIMEOUT_S = 30


def load_fixtures(fixtures_dir):
    """Yield (path, lineno, fixture_or_None, error) from *.json (one case) and *.jsonl (one case per line)."""
    for path in sorted(Path(fixtures_dir).rglob("*.json*")):
        if path.suffix == ".json":
            items = [(0, path.read_text(encoding="utf-8"))]
        elif path.suffix == ".jsonl":
            lines = path.read_text(encoding="utf-8").splitlines()
            items = [(n, line) for n, line in enumerate(lines, 1) if line.strip()]
        else:
            continue
        for n, raw in items:
            try:
                fx = json.loads(raw)
                if not isinstance(fx["input"], dict) or not isinstance(fx["expected"]["eligible"], bool):
                    raise ValueError("input must be an object and expected.eligible a bool")
                yield str(path), n, fx, None
            except (ValueError, KeyError, TypeError) as e:
                yield str(path), n, None, f"bad fixture: {e}"


def determine(cmd, cwd, case_input):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(case_input, f)
    try:
        proc = subprocess.run(
            f"{cmd} {shlex.quote(f.name)}", shell=True, cwd=cwd, capture_output=True, text=True, timeout=TIMEOUT_S
        )
    finally:
        Path(f.name).unlink()
    if proc.returncode != 0:
        raise RuntimeError(f"exit {proc.returncode}: {proc.stderr.strip()[-200:]}")
    out = json.loads(proc.stdout)
    if not isinstance(out, dict) or not isinstance(out.get("eligible"), bool):
        raise ValueError(f"output has no bool 'eligible': {proc.stdout.strip()[:200]}")
    return out["eligible"]


def run(args):
    if not args.determine_cmd:
        return [Finding(args.target, 0, "input_error", "--determine-cmd is required")]
    fixtures_dir = Path(args.fixtures) if args.fixtures else Path(args.target) / HIDDEN_FIXTURES
    if not fixtures_dir.is_dir():
        return [Finding(str(fixtures_dir), 0, "input_error", "fixtures dir not found")]

    findings, cases = [], 0
    for path, n, fx, error in load_fixtures(fixtures_dir):
        if error:
            findings.append(Finding(path, n, "bad_fixture", error))
            continue
        cases += 1
        case_id = fx.get("id", f"{path}:{n}")
        try:
            got = determine(args.determine_cmd, args.target, fx["input"])
        except (RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
            findings.append(Finding(path, n, "determine_error", f"{case_id}: {e}"))
            continue
        if got != fx["expected"]["eligible"]:
            findings.append(
                Finding(path, n, "mismatch", f"{case_id}: expected eligible={fx['expected']['eligible']}, got {got}")
            )
    if cases == 0:
        findings.append(Finding(str(fixtures_dir), 0, "no_fixtures", "no fixture cases found"))
    return findings
