#!/usr/bin/env bash
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
TD=gov/adapter/testdata
PROFILE=$TD/profile_all_gates.yaml
failures=0

python3 <<'PY' || failures=1
import sys
from pathlib import Path

sys.path.insert(0, str(Path("gov").resolve()))
from adapter.check import check

TD = Path("gov/adapter/testdata")
PROFILE = TD / "profile_all_gates.yaml"
SHAPES = ("shape_a", "shape_b", "shape_c")
GATES = ("G1", "G2", "G3", "G4", "G6", "G7", "G8", "G9")
VARIANTS = ("good", "bad")


def verdict_vector(shape: str, variant: str) -> list[str]:
    target = TD / shape / variant
    cfg = TD / shape / "adapter.yaml"
    out = check(target, config_path=cfg, profile_path=PROFILE, output_format="json")
    if out.get("exit_code") == 2:
        raise SystemExit(out.get("error", "config error"))
    by_gate = {r["gate"]: r["status"] for r in out["results"]}
    return [by_gate.get(g, "?") for g in GATES]


print("Gate verdict vectors (pass|fail per gate):")
print("gates: " + " ".join(GATES))
ref_good = ref_bad = None
for variant in VARIANTS:
    rows = {}
    for shape in SHAPES:
        rows[shape] = verdict_vector(shape, variant)
    ref = rows["shape_a"]
    for shape in SHAPES:
        if rows[shape] != ref:
            print(f"FAIL  {variant}: {shape} {rows[shape]} != reference {ref}")
            raise SystemExit(1)
    if variant == "good":
        ref_good = ref
    else:
        ref_bad = ref
    for shape, vec in rows.items():
        print(f"  {variant:4} {shape}: " + " ".join(vec))

expected_good = ["pass"] * len(GATES)
expected_bad = ["fail"] * len(GATES)
if ref_good != expected_good:
    print(f"FAIL  good reference {ref_good} != all pass")
    raise SystemExit(1)
if ref_bad != expected_bad:
    print(f"FAIL  bad reference {ref_bad} != all fail")
    raise SystemExit(1)

print("PASS  all shapes share identical verdict vectors for good and bad")
PY

if python3 -m gov.adapter inject --stage build --format text | grep -q "gov-manifest.json"; then
  echo "PASS  inject build mentions manifest"
else
  echo "FAIL  inject build"
  failures=$((failures + 1))
fi

echo
if [[ $failures == 0 ]]; then
  echo "ALL ADAPTER CHECKS PASSED"
else
  echo "ADAPTER CHECK(S) FAILED"
  exit 1
fi