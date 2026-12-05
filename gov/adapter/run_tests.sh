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

if python3 -m gov.adapter inject --stage spec --format text | grep -q "data_fields"; then
  echo "PASS  inject spec requires manifest fields"
else
  echo "FAIL  inject spec"
  failures=$((failures + 1))
fi

if python3 -m gov.adapter inject --stage build --format text | grep -q "DEVELOP"; then
  echo "PASS  inject build alias → develop"
else
  echo "FAIL  inject build alias"
  failures=$((failures + 1))
fi

python3 <<'PYURL' || failures=1
import json, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path("gov").resolve()))
from adapter.check import check
from adapter.promote import promote_check

TD = Path("gov/adapter/testdata")
PROFILE = TD / "profile_all_gates.yaml"

srv = subprocess.Popen(
    [sys.executable, str(TD / "fake_dev_server.py"), "--port", "0"],
    stdout=subprocess.PIPE,
    text=True,
)
line = srv.stdout.readline()
info = json.loads(line)
base = info["base_url"]

def url_cfg(name: str):
    return TD / name

try:
    for label, cfg_name, want in (
        ("url good-a", "remote_good_a.yaml", 0),
        ("url bad-a", "remote_bad_a.yaml", 1),
        ("url good-b", "remote_good_b.yaml", 0),
        ("url bad-b", "remote_bad_b.yaml", 1),
    ):
        out = check(url=base, config_path=url_cfg(cfg_name), profile_path=PROFILE, output_format="json")
        code = out.get("exit_code", 2)
        if code != want:
            print(f"FAIL  check --url {label} exit={code} want {want}")
            raise SystemExit(1)
        print(f"PASS  check --url {label} (exit={code})")

    for label, cfg_name, want in (
        ("promote good-a", "remote_good_a.yaml", 0),
        ("promote bad-a", "remote_bad_a.yaml", 1),
    ):
        out = promote_check(url=base, app_id="demo", version="sha-test", config_path=url_cfg(cfg_name), profile_path=PROFILE, sink=None)
        code = out.get("exit_code", 2)
        dec = out.get("decision", {}).get("decision")
        if code != want or (want == 0 and dec != "promote") or (want == 1 and dec != "block"):
            print(f"FAIL  promote-check {label} exit={code} decision={dec}")
            raise SystemExit(1)
        print(f"PASS  promote-check {label} (decision={dec})")
finally:
    srv.terminate()
    srv.wait(timeout=5)

print("PASS  fake dev server url + promote-check")
PYURL

echo
if [[ $failures == 0 ]]; then
  echo "ALL ADAPTER CHECKS PASSED"
else
  echo "ADAPTER CHECK(S) FAILED"
  exit 1
fi