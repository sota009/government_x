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

echo
if [[ $failures == 0 ]]; then
  echo "ALL 8 CHECKS PASSED"
else
  echo "$failures CHECK(S) FAILED"
  exit 1
fi
