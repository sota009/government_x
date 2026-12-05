# Gov adapter (`gov/adapter/`)

Stable glue between **any** factory core pipeline and the gov pack (instructions, contracts, gates). Stdlib + PyYAML only.

Aligns with a **SPEC → DEVELOP → REVIEW** core and **dev → production** promotion.

## CLI

From repository root:

```bash
# Pipeline prompts (aliases: plan→spec, build→develop, repair→develop+repair framing)
python3 -m gov.adapter inject --stage spec|develop|review [--format text|json]

# Local checkout
python3 -m gov.adapter check --target <app_dir> [--config adapter.yaml] [--format json|jsonl|junit|sarif|markdown]

# Deployed dev environment (fetches manifest/logs per adapter.yaml remote section)
export GOV_DEV_AUTH="Bearer …"   # optional; name configured by auth_header_env
python3 -m gov.adapter check --url <dev-base-url> [--config adapter.yaml]

# Promotion gate before production
python3 -m gov.adapter promote-check --url <dev> --app <id> --version <sha> [--config adapter.yaml]
```

Exit codes: `check` / `promote-check` use `0` pass/promote, `1` fail/block, `2` config error.

`promote-check` prints decision JSON: `{decision, failed_gates, findings, evidence_links, …}`. On **block**, writes an accountability draft (`status: detected`, `trigger.source: gate_failure`) and emits `promotion_decision` + `incident_opened` events.

## Python API

```python
from gov.adapter import inject, check, promote_check

spec = inject("spec")["text"]
report = check(url="https://dev.example.gov/myapp/", config_path=Path("adapter.yaml"))
decision = promote_check(url="https://dev…", app_id="benefits", version=sha)
```

## Mapping (`adapter.yaml`)

- **Disk defaults:** `gov-manifest.json`, `logs/*.jsonl`, `accountability/`.
- **Remote:** `remote.manifest_path` (default `/.well-known/gov-manifest.json`), `logs_url`, `telemetry_url`, `local_export_dir` (merge static gate inputs), `auth_header_env` (env var name only — never secrets in YAML).
- **Live probes:** `pii_sample_paths` (G1), `agent_tools_url` + `agent_submit_probe_url` (G8).

## Canonical events (`events.py`)

| `type` | Purpose |
| --- | --- |
| `gate_result` | Per-gate pass/fail + findings |
| `promotion_decision` | `promote` or `block` for an app version |
| `incident_opened` | Accountability draft created on block |
| `incident_status` / `report_published` | Lifecycle hooks for dashboards |

Every event includes `ts` (RFC3339 UTC) and `type`.

## Integration points

1. **inject** — SPEC / DEVELOP / REVIEW prompts (manifest spec content, implementation rules, G1–G9 review checklist).
2. **check** — local `--target` or remote `--url` → canonical view → gates G1–G9.
3. **events** — JSONL to stdout / file / webhook for the factory dashboard.

See `examples/core_hook.py`.

## Tests

```bash
bash gov/adapter/run_tests.sh
```

Includes a local fake dev HTTP server (`testdata/fake_dev_server.py`) for `--url` and `promote-check`.