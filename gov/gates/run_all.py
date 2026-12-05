#!/usr/bin/env python3
"""Run gates from a gov profile against a generated app directory. Prints JSONL gate_result events."""
import argparse
import json
import re
import sys
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path

# Allow running as script without install
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate.cli import GATES  # noqa: E402
from gate.result import Finding, GateResult  # noqa: E402

PROFILE_GATE_RE = re.compile(r"^\s*gate:\s*(G\d+)\s*$", re.MULTILINE)

try:
    import yaml
except ImportError:
    yaml = None  # type: ignore

PROFILE_TO_CLI = {
    "G1": "g1_pii",
    "G2": "g2_oracle",
    "G3": "g3_consent",
    "G4": "g4_audit",
    "G6": "g6_reuse_provenance",
    "G7": "g7_purpose_limitation",
    "G8": "g8_agent_interface",
    "G9": "g9_accountability",
}

DEFAULT_ORDER = ["G1", "G2", "G3", "G4", "G6", "G7", "G8", "G9"]


def _ts():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def gates_from_profile(path: Path) -> list[str]:
    if not path.is_file():
        return DEFAULT_ORDER
    text = path.read_text(encoding="utf-8")
    if yaml is not None:
        try:
            doc = yaml.safe_load(text)
        except Exception:
            doc = None
        if isinstance(doc, dict):
            gates: list[str] = []
            for req in doc.get("requirements") or []:
                if not isinstance(req, dict):
                    continue
                g = req.get("gate")
                if g is None or g == "null":
                    continue
                gates.append(str(g))
            if gates:
                return gates
    found = PROFILE_GATE_RE.findall(text)
    return found if found else DEFAULT_ORDER


def run_gate(cli_name: str, target: str) -> GateResult:
    args = Namespace(target=target, fixtures=None, determine_cmd=None)
    if cli_name == "g2_oracle":
        root = Path(target)
        fixtures = root / "gov" / "fixtures" / "hidden"
        if not fixtures.is_dir():
            fixtures = Path(__file__).resolve().parent / "testdata" / "g2" / "fixtures"
        args.fixtures = str(fixtures)
        args.determine_cmd = "python3 determine.py" if (root / "determine.py").is_file() else None
        if args.determine_cmd is None:
            return GateResult(cli_name, [Finding(target, 0, "skipped", "g2_oracle needs determine.py in target")])

    try:
        findings = GATES[cli_name](args)
    except Exception as e:
        findings = [Finding(target, 0, "gate_error", f"{type(e).__name__}: {e}")]
    return GateResult(cli_name, findings)


def emit_event(result: GateResult, profile_gate: str):
    line = {
        "ts": result.ts or _ts(),
        "type": "gate_result",
        "gate": profile_gate,
        "status": "pass" if result.passed else "fail",
        "findings": [
            {"path": f.path, "line": f.line, "kind": f.kind, "detail": f.detail} for f in result.findings
        ],
    }
    print(json.dumps(line, separators=(",", ":")))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run gov gates from profile against a generated app.")
    parser.add_argument("--profile", required=True, help="gov profile YAML (e.g. gov/profile/gov_baseline.yaml)")
    parser.add_argument("--target", required=True, help="generated app directory")
    args = parser.parse_args(argv)

    profile = Path(args.profile)
    gate_ids = gates_from_profile(profile)
    exit_code = 0
    for gid in gate_ids:
        cli = PROFILE_TO_CLI.get(gid)
        if not cli or cli not in GATES:
            continue
        result = run_gate(cli, args.target)
        emit_event(result, gid)
        if not result.passed:
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    sys.exit(main())