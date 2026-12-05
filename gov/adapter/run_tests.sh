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

REQ=gov/requests/ward-office-procedures.md
if python3 -m gov.adapter inject --stage spec --request "$REQ" --format text | grep -q "Selected capabilities"; then
  if python3 -m gov.adapter inject --stage spec --request "$REQ" --format text | grep -q "identity-link"; then
    echo "PASS  inject spec with ward request capabilities"
  else
    echo "FAIL  inject spec ward request missing capability text"
    failures=$((failures + 1))
  fi
else
  echo "FAIL  inject spec ward request"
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
        import tempfile
        draft = Path(tempfile.mkdtemp()) / "draft.json"
        out = promote_check(
            url=base,
            app_id="demo",
            version="sha-test",
            config_path=url_cfg(cfg_name),
            profile_path=PROFILE,
            sink=None,
            draft_path=draft,
        )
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

python3 <<'PYGIT' || failures=1
import shutil, subprocess, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path("gov").resolve()))
from adapter.promote import promote_check

ROOT = Path.cwd()
TD = Path("gov/adapter/testdata")
PROFILE = TD / "profile_all_gates.yaml"
CFG = TD / "shape_a" / "adapter.yaml"

head_before = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True)
sentinel = ROOT / ".gov_adapter_wt_sentinel"
sentinel.write_text("untouched\n")

tmpdir = tempfile.mkdtemp(prefix="gov-git-promote-")
repo = Path(tmpdir)


def git(*args):
    subprocess.check_call(["git", "-C", str(repo), *args], stdout=subprocess.DEVNULL)


def branch_with(variant: str, name: str):
    git("checkout", "main")
    git("checkout", "-b", name)
    dest = repo / "apps" / "demo"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(TD / "shape_a" / variant, dest)
    git("add", ".")
    git("commit", "-m", f"add {variant} app")


git("init")
git("config", "user.email", "gov@test.local")
git("config", "user.name", "Gov Test")
(repo / "README.md").write_text("production placeholder\n")
git("add", "README.md")
git("commit", "-m", "main")
git("branch", "-M", "main")
branch_with("good", "dev-good")
branch_with("bad", "dev-bad")

ok = promote_check(
    repo=repo,
    ref="dev-good",
    base="main",
    app_dir="apps/demo",
    app_id="demo",
    config_path=CFG,
    profile_path=PROFILE,
    sink=None,
)
if ok.get("exit_code") != 0 or ok["decision"].get("decision") != "promote":
    print("FAIL  git promote dev-good", ok)
    raise SystemExit(1)
print("PASS  git promote-check dev-good → promote")

import tempfile as _tf

draft_dir = Path(_tf.mkdtemp())
bad = promote_check(
    repo=repo,
    ref="dev-bad",
    base="main",
    app_dir="apps/demo",
    app_id="demo",
    config_path=CFG,
    profile_path=PROFILE,
    sink=None,
    draft_path=draft_dir / "draft.json",
)
if bad.get("exit_code") != 1 or bad["decision"].get("decision") != "block":
    print("FAIL  git promote dev-bad", bad)
    raise SystemExit(1)
sha = bad["decision"].get("evidence", {}).get("commit_sha")
if not sha:
    print("FAIL  missing commit_sha evidence")
    raise SystemExit(1)
print(f"PASS  git promote-check dev-bad → block (sha={sha[:8]})")

head_after = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True)
if head_after != head_before:
    print("FAIL  caller HEAD changed")
    raise SystemExit(1)
if sentinel.read_text() != "untouched\n":
    print("FAIL  caller working tree sentinel mutated")
    raise SystemExit(1)
sentinel.unlink(missing_ok=True)
print("PASS  caller git working tree untouched")

shutil.rmtree(tmpdir, ignore_errors=True)
PYGIT

python3 -c "import yaml; yaml.safe_load(open('gov/adapter/ci/github-actions/gov-promotion-gate.yml')); yaml.safe_load(open('gov/adapter/ci/github-actions/caller-example.yml')); print('PASS  workflow YAML parses')" || failures=1
if command -v actionlint >/dev/null 2>&1; then
  actionlint gov/adapter/ci/github-actions/gov-promotion-gate.yml gov/adapter/ci/github-actions/caller-example.yml && echo "PASS  actionlint" || failures=1
fi

echo
if [[ $failures == 0 ]]; then
  echo "ALL ADAPTER CHECKS PASSED"
else
  echo "ADAPTER CHECK(S) FAILED"
  exit 1
fi