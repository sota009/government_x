#!/usr/bin/env bash
# Runs each gate on its good sample (expect exit 0, pass:true) and bad sample (expect exit 1, pass:false).
set -u
cd "$(dirname "$0")"
TD=testdata
failures=0

check() {
  local label=$1 want_exit=$2 want_pass=$3
  shift 3
  local out code got_pass
  out=$(python3 -m gate "$@")
  code=$?
  got_pass=$(printf '%s\n' "$out" | python3 -c '
import json, sys
lines = sys.stdin.read().splitlines()
print(json.loads(lines[0])["pass"] if len(lines) == 1 else "not-one-line")' 2>/dev/null)
  if [[ $code == "$want_exit" && $got_pass == "$want_pass" ]]; then
    echo "PASS  $label  (exit=$code pass=$got_pass)"
  else
    echo "FAIL  $label  (exit=$code want $want_exit, pass=$got_pass want $want_pass)"
    failures=$((failures + 1))
  fi
  echo "      $out"
}

check "g1_pii good"     0 True  g1_pii --target $TD/g1/good
check "g1_pii bad"      1 False g1_pii --target $TD/g1/bad
check "g2_oracle good"  0 True  g2_oracle --target $TD/g2/good --fixtures $TD/g2/fixtures --determine-cmd "python3 determine.py"
check "g2_oracle bad"   1 False g2_oracle --target $TD/g2/bad --fixtures $TD/g2/fixtures --determine-cmd "python3 determine.py"
check "g3_consent good" 0 True  g3_consent --target $TD/g3/good
check "g3_consent bad"  1 False g3_consent --target $TD/g3/bad
check "g4_audit good"   0 True  g4_audit --target $TD/g4/good
check "g4_audit bad"    1 False g4_audit --target $TD/g4/bad
check "g6_reuse good"   0 True  g6_reuse_provenance --target $TD/g6/good
check "g6_reuse bad"    1 False g6_reuse_provenance --target $TD/g6/bad
check "g7_purpose good" 0 True  g7_purpose_limitation --target $TD/g7/good
check "g7_purpose bad"  1 False g7_purpose_limitation --target $TD/g7/bad
check "g8_agent good"   0 True  g8_agent_interface --target $TD/g8/good
check "g8_agent bad"    1 False g8_agent_interface --target $TD/g8/bad
check "g9_accountability good" 0 True  g9_accountability --target $TD/g9/good
check "g9_accountability bad"  1 False g9_accountability --target $TD/g9/bad

pip install -q jsonschema pyyaml 2>/dev/null || true

CONTRACT_EX=../contracts/examples/incident-fy2027-limits.json
redact_pub=$(mktemp)
redact_agency=$(mktemp)
if python3 ../accountability/redact.py --audience public --in "$CONTRACT_EX" --out "$redact_pub" \
   && python3 ../accountability/redact.py --audience agency --in "$CONTRACT_EX" --out "$redact_agency"; then
  if python3 -c "
import json, sys
sys.path.insert(0, '../accountability')
from pathlib import Path
from redact_lib import load_policy, redact_record, scan_leaks, load_schema
import jsonschema
policy = load_policy()
schema = load_schema()
ex = json.loads(Path('$CONTRACT_EX').read_text())
jsonschema.validate(ex, schema)
for aud, path in [('public', '$redact_pub'), ('agency', '$redact_agency')]:
    text = Path(path).read_text()
    leaks = scan_leaks(text, aud, policy)
    if leaks:
        raise SystemExit(f'{aud} leaks: {leaks}')
pub = json.loads(Path('$redact_pub').read_text())
assert 'root_cause' not in pub
assert 'id' not in pub
agen = json.loads(Path('$redact_agency').read_text())
assert 'root_cause' not in agen
assert 'verification' in agen
# public dashboard keeps only programs+citizen_harm under impact (counts not published)
assert 'affected_cases_count' not in pub.get('impact', {})
print('ok')
"; then
    echo "PASS  contract incident redact (public+agency, schema, no leaks)"
  else
    echo "FAIL  contract incident redact"
    failures=$((failures+1))
  fi
else
  echo "FAIL  redact.py on contract example"
  failures=$((failures+1))
fi
rm -f "$redact_pub" "$redact_agency" 2>/dev/null || true
python3 validate_test_manifests.py || failures=$((failures + 1))

# run_all against real profile: must emit G6 pass for g6/good (other gates may fail on minimal target)
run_all_out=$(python3 run_all.py --profile ../../profile/gov_baseline.yaml --target "$TD/g6/good")
g6_status=$(printf '%s\n' "$run_all_out" | python3 -c '
import json, sys
for line in sys.stdin:
    if not line.strip():
        continue
    o = json.loads(line)
    if o.get("gate") == "G6":
        print(o.get("status", ""))
        break
else:
    print("missing")
' 2>/dev/null)
if [[ $g6_status == pass ]]; then
  echo "PASS  run_all real profile G6 on g6/good  (status=$g6_status)"
else
  echo "FAIL  run_all real profile G6 on g6/good  (status=$g6_status)"
  echo "      $run_all_out"
  failures=$((failures + 1))
fi

python3 check_reuse_integration.py || failures=$((failures + 1))

bash ../adapter/run_tests.sh || failures=$((failures + 1))

echo
if [[ $failures == 0 ]]; then
  echo "ALL CHECKS PASSED"
else
  echo "$failures CHECK(S) FAILED"
  exit 1
fi
