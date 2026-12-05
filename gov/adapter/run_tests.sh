#!/usr/bin/env bash
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
TD=gov/adapter/testdata
PROFILE=$TD/profile_g1_only.yaml
failures=0

run_g1_via_gate() {
  local label=$1 target=$2 config=$3 want_pass=$4
  local tmp code got
  tmp=$(mktemp -d)
  python3 -m gov.adapter normalize --target "$target" --config "$config" --out "$tmp/canonical" >/dev/null || true
  out=$(cd gov/gates && python3 -m gate g1_pii --target "$tmp/canonical")
  code=$?
  got=$(printf '%s\n' "$out" | python3 -c 'import json,sys; print(json.loads(sys.stdin.read())["pass"])')
  want_exit=0
  [[ $want_pass == False ]] && want_exit=1
  if [[ $code == $want_exit && $got == $want_pass ]]; then
    echo "PASS  $label (exit=$code pass=$got)"
  else
    echo "FAIL  $label (exit=$code want $want_exit, pass=$got want $want_pass)"
    echo "      $out"
    failures=$((failures + 1))
  fi
  rm -rf "$tmp"
}

for shape in shape_a shape_b shape_c; do
  cfg=$TD/$shape/adapter.yaml
  run_g1_via_gate "$shape good" "$TD/$shape/good" "$cfg" True
  run_g1_via_gate "$shape bad" "$TD/$shape/bad" "$cfg" False
done

check_exit() {
  local label=$1 target=$2 config=$3 profile=$4 want=$5
  local code
  code=$(python3 -m gov.adapter check --target "$target" --config "$config" --profile "$profile" --format json 2>/dev/null | head -1)
  code_ret=$?
  # exit code is from check command, not json
  set +e
  python3 -m gov.adapter check --target "$target" --config "$config" --profile "$profile" --format json >/dev/null 2>/dev/null
  code_ret=$?
  set -e
  if [[ $code_ret == $want ]]; then
    echo "PASS  adapter check exit $label (exit=$code_ret)"
  else
    echo "FAIL  adapter check exit $label (exit=$code_ret want $want)"
    failures=$((failures + 1))
  fi
}

check_exit "shape_a good" "$TD/shape_a/good" "$TD/shape_a/adapter.yaml" "$PROFILE" 0
check_exit "shape_a bad" "$TD/shape_a/bad" "$TD/shape_a/adapter.yaml" "$PROFILE" 1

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
  echo "$failures ADAPTER CHECK(S) FAILED"
  exit 1
fi