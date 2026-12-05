# Gov adapter (`gov/adapter/`)

Stable glue between **any** factory core pipeline and the gov pack (instructions, contracts, gates). Stdlib + PyYAML only.

Aligns with a **SPEC → DEVELOP → REVIEW** core. Generated apps land on a **dev git branch**; what passes app-level gates may be **promoted (merged)** into the production branch.

## CLI

From repository root:

```bash
# Pipeline prompts (aliases: plan→spec, build/repair→develop)
python3 -m gov.adapter inject --stage spec|develop|review [--format text|json]

# Local checkout
python3 -m gov.adapter check --target <app_dir> [--config adapter.yaml]

# Optional deployed URL (secondary)
python3 -m gov.adapter check --url <base-url> [--config adapter.yaml]

# Promotion gate — primary: git dev ref before merge to prod
python3 -m gov.adapter promote-check \
  --repo <path> --ref <dev-branch-or-sha> \
  [--base <prod-branch>] [--app-dir <subdir>] \
  [--config adapter.yaml] [--sarif-out gate.sarif]

# Secondary: --target or --url instead of --repo+--ref
```

Exit codes: `check` / `promote-check` use `0` pass/promote, `1` fail/block, `2` config error.

`promote-check` prints decision JSON: `{decision, failed_gates, findings, evidence: {commit_sha, paths, diff_files, …}}`. Uses **`git archive`** into a temp dir (caller working tree untouched). On **block**, writes an accountability draft (`status: detected`, `trigger.source: gate_failure`).

Auth for optional `--url` checks: set env var named in `adapter.yaml` → `remote.auth_header_env` (never secrets in YAML).

## Python API

```python
from gov.adapter import inject, promote_check

spec = inject("spec")["text"]
out = promote_check(repo=".", ref="dev", base="main", app_dir="apps/generated")
```

## CI

Reusable workflow: `gov/adapter/ci/github-actions/gov-promotion-gate.yml`  
Caller example: `gov/adapter/ci/github-actions/caller-example.yml`

Runs `promote-check` on PRs into production and pushes to the dev branch; fails the job on block; uploads decision JSON, accountability draft, and optional SARIF; writes markdown findings to the job summary.

## Mapping (`adapter.yaml`)

Disk defaults plus optional `remote:` for `--url` checks. See `testdata/` for layout examples.

## Tests

```bash
bash gov/adapter/run_tests.sh
```

Includes shape parity, optional fake HTTP server, **temp git repo** promote/block, and workflow YAML validation.

See `examples/core_hook.py`.