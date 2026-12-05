# Gov adapter (`gov/adapter/`)

Stable glue between **any** factory core pipeline and the gov pack (instructions, contracts, gates). Stdlib + PyYAML only.

## CLI

From repository root:

```bash
python3 -m gov.adapter inject --stage plan|build|review|repair [--format text|json]
python3 -m gov.adapter check --target <app_dir> [--config adapter.yaml] [--format json|jsonl|junit|sarif|markdown]
python3 -m gov.adapter normalize --target <app_dir> --out /tmp/canonical [--config adapter.yaml]
```

Exit codes for `check`: `0` pass, `1` fail, `2` config/target error.

## Python API

```python
from gov.adapter import inject, check

prompt = inject("build", fmt="text")["text"]
report = check("/path/to/app", output_format="markdown")
```

## Mapping (`adapter.yaml`)

Defaults match today's layout (`gov-manifest.json`, `logs/*.jsonl`, `accountability/`). Override manifest path, embedded JSON pointer, log sources (`jsonl` | `json_array` | `plain`+`regex`), and `field_map` / `value_aliases` for foreign event shapes. See `adapter.yaml` and `testdata/` for examples.

## Canonical events (`events.py`)

All sinks emit JSON lines (stdout, optional file, optional webhook) with this shape:

| `type` | Fields |
| --- | --- |
| `gate_result` | `gate`, `status` (`pass`\|`fail`), `findings[]` with `path`, `line`, `kind`, `detail` |
| `incident_opened` | `incident_id`, `trigger`, `summary` |
| `incident_status` | `incident_id`, `status`, `note` |
| `report_published` | `incident_id`, `audience`, `path` |

Every event includes `ts` (RFC3339 UTC) and `type`.

## Integration points

1. **inject** — prepend stage instructions + profile `factory_instruction` lines before each agent stage.
2. **check** — normalize app artifacts, run gates G1–G9 from profile, return machine/human formats.
3. **events** — stream canonical `gate_result` (and accountability events from your core) to the dashboard JSONL consumer.

See `examples/core_hook.py` for a minimal loop.

## Tests

```bash
bash gov/adapter/run_tests.sh
```

Included from `gov/gates/run_tests.sh`.