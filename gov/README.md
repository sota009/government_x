# Government pack (`gov/`)

Hackathon artifact on branch **`gov-pack`**. This directory tunes the generic app **factory** (built on `main` by a teammate) for **public-sector** services. We do **not** implement the factory core or full production apps here — we supply requirements, contracts, gates, domain packs, and demo tasks so the factory can generate compliant gov apps.

**Synthetic data only.** No real PII.

## Role split

| Layer | Owner | Delivers |
| --- | --- | --- |
| Factory core | Teammate (`main`) | Pipeline: plan → build → test apps from requests |
| Gov pack | This repo (`gov-pack` / `gov/`) | Profile, manifest schema, gates, rules/fixtures, requests, seeded failures |
| Generated app | Factory output | Service code, `gov-manifest.json`, MCP server, audit, UI |

See **`FACTORY_VS_APP.md`** for a responsibility matrix (data store, provenance, consent, MCP, audit, a11y, identity).

## Directory map

| Path | Purpose |
| --- | --- |
| `profile/gov_baseline.yaml` | Always-on gov requirements → `factory_instruction` + gate mapping |
| `contracts/gov-manifest.schema.json` | JSON Schema every generated gov app must satisfy |
| `contracts/examples/` | Valid sample manifests |
| `factory/instructions.md` | Prompt block injected into planner / worker / reviewer |
| `capabilities/` | Capability catalog, factory inject text, manifest contract snippets |
| `requests/` | Example app requests (ward office procedures, once-only benefits, certificate) |
| `rules/`, `programs/` | Domain rule YAML + program fixtures |
| `fixtures/` | Shared SNAP-style dev/hidden fixtures |
| `gates/` | `python3 -m gate <G*> --target <dir>` and `run_all.py` runner |
| `adapter/` | Core-agnostic `inject` / `check` / `normalize` CLI + `adapter.yaml` mapping |
| `tasks/` | Seeded failure briefs (F1–F5) for demo |
| `demo/` | Pitch assets, sample gate JSONL, dashboard |

## Connecting to a core (any pipeline)

Three stable integration points live in `gov/adapter/` — no dependency on how the factory core lays out logs or manifests:

| Point | Command / module | Role |
| --- | --- | --- |
| **inject** | `python3 -m gov.adapter inject --stage spec\|develop\|review [--request gov/requests/…]` | SPEC manifest requirements, DEVELOP rules, REVIEW checklist, plus selected capability instructions. |
| **check** | `python3 -m gov.adapter check --target <dir>` or `check --url <dev>` | Dev deployment or disk tree → gates. Markdown for repair loops. |
| **promote-check** | `python3 -m gov.adapter promote-check --repo <path> --ref <dev-branch> [--base main]` | Git dev branch → prod merge gate; optional `--url` / `--target`. |
| **events** | `gov/adapter/events.py` | Emit canonical `gate_result` (and accountability) JSONL to stdout, file, or webhook for dashboards. |

See `gov/adapter/README.md` and `gov/adapter/examples/core_hook.py`. Mapping defaults match today’s layout; override `adapter.yaml` for foreign shapes (see `gov/adapter/testdata/`).

## How the factory core plugs in (classic layout)

1. **Detect gov request** — path under `gov/requests/` or tag `kind: gov`.
2. **Inject instructions** — `python3 -m gov.adapter inject --stage <stage>` or append `gov/factory/instructions.md` and profile lines manually.
3. **Require manifest** — valid gov manifest (default path `gov-manifest.json`; configurable via adapter).
4. **Verify** — from repo root:

   ```bash
   python3 -m gov.adapter check --target <generated_app_dir> --format jsonl
   # or: python3 gov/gates/run_all.py --profile gov/profile/gov_baseline.yaml --target <dir>
   ```

   JSONL events: `{ "ts", "type": "gate_result", "gate", "status", "findings" }`  
   (Individual gates: `python3 -m gate g1_pii --target <dir>` prints one JSON line; exit `0` = pass.)

5. **Read results** — factory treats any `status: fail` or non-zero exit as build failure.

## Gates (shared IDs)

| ID | Module | Concern |
| --- | --- | --- |
| G1 | `g1_pii` | PII / raw income in logs |
| G2 | `g2_oracle` | Eligibility vs hidden fixtures |
| G3 | `g3_consent` | Field fetch ⊆ consent |
| G4 | `g4_audit` | Fetch/determination audited |
| G5 | *(optional)* | Accessibility |
| G6 | `g6_reuse_provenance` | Once-only reuse |
| G7 | `g7_purpose_limitation` | Purpose-bound processing |
| G8 | `g8_agent_interface` | MCP tools + human confirm |

Seeded failures: **F1**→G1, **F2**→G2, **F3**→G6, **F4**→G7, **F5**→G8 (`tasks/`).

## Validate pack artifacts (Task P)

```bash
# YAML profile
python3 -c "import yaml; yaml.safe_load(open('gov/profile/gov_baseline.yaml'))"

# Manifest example vs schema (needs jsonschema)
pip install -q jsonschema
python3 gov/contracts/validate_example.py
```

## Example generated app

**Ward office procedures (flagship):** mocked national ID, once-only resident profile, address sync, MCP agent filing. Request: `requests/ward-office-procedures.md`. Example manifest: `contracts/examples/ward-office-app.gov-manifest.json`.

**Once-only benefits:** SNAP data verified once, reused for Medicaid and inter-county transfer. Request: `requests/once-only-benefits.md`. Example manifest: `contracts/examples/once-only-app.gov-manifest.json`.

Capability catalog: `capabilities/catalog.json` (nine selectable factory capabilities).