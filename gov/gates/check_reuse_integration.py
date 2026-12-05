#!/usr/bin/env python3
"""Run G3/G6/G7/G8 on materialized gov/fixtures/reuse journeys."""

from __future__ import annotations

import shutil
import sys
import tempfile
from argparse import Namespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate.cli import GATES  # noqa: E402
from reuse_to_target import GATE_CLI, materialize  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
REUSE_DIRS = [ROOT / "fixtures" / "reuse" / "dev", ROOT / "fixtures" / "reuse" / "hidden"]

try:
    import yaml
except ImportError:
    print("FAIL: PyYAML required (pip install pyyaml)", file=sys.stderr)
    sys.exit(2)


def main() -> int:
    failures = 0
    checked = 0
    tmp_root = Path(tempfile.mkdtemp(prefix="reuse-gates-"))
    try:
        for d in REUSE_DIRS:
            for path in sorted(d.glob("*.yaml")):
                doc = yaml.safe_load(path.read_text(encoding="utf-8"))
                expected = doc.get("expected_gates") or {}
                out = tmp_root / path.stem
                if out.exists():
                    shutil.rmtree(out)
                materialize(path, out)
                for gate_id, outcome in expected.items():
                    if outcome == "skip":
                        continue
                    cli = GATE_CLI.get(gate_id)
                    if not cli or cli not in GATES:
                        continue
                    checked += 1
                    args = Namespace(target=str(out), fixtures=None, determine_cmd=None)
                    findings = GATES[cli](args)
                    passed = not findings
                    want_pass = outcome == "pass"
                    label = f"{path.name} {gate_id}"
                    if passed == want_pass:
                        print(f"PASS  {label}  (pass={passed})")
                    else:
                        failures += 1
                        print(f"FAIL  {label}  (pass={passed} want {want_pass})")
                        for f in findings[:5]:
                            print(f"      finding: {f.kind}: {f.detail}")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    if failures:
        print(f"\n{failures} REUSE INTEGRATION CHECK(S) FAILED (ran {checked})")
        return 1
    print(f"\nPASS reuse_integration checks={checked}")
    return 0


if __name__ == "__main__":
    sys.exit(main())