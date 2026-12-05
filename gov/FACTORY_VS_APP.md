# Factory core vs gov pack vs generated app

| Responsibility | Factory core (main branch, teammate) | Gov pack (`gov/` on `gov-pack`) | Generated gov app |
| --- | --- | --- | --- |
| **Pipeline** | Takes an app request, plans/builds/tests code via agents | Supplies profile, contracts, gates, rules/fixtures, seeded tasks | Implements one service (UI, APIs, connectors) |
| **Requirements injection** | Merges `factory_instruction` lines from `profile/gov_baseline.yaml` into planner/worker/reviewer prompts | Authors profile + `factory/instructions.md` | Follows injected requirements in its codebase |
| **Data store** | May scaffold storage; does not define citizen record policy | Requires manifest `data_fields[]` (PII class, retention, reuse) | Owns DB/files; honors retention and field catalog in `gov-manifest.json` |
| **Provenance** | Prompts builders to attach source + verification time | Gate **G6** + GOV-006 factory instructions | Writes provenance on reuse; blocks stale unverified fields |
| **Consent ledger** | May generate consent UI/API stubs | Gate **G3**, **G7** + program/fixture contracts | Stores grants; enforces scope/purpose per manifest `consents[]` |
| **MCP agent interface** | Does not implement citizen-facing MCP server | Gate **G8** + GOV-008; schema `agent_interface` | Hosts MCP server; tools match manifest (confirm-before-submit on writes) |
| **Audit** | Runs gates in CI | Gate **G4**, audit event list in manifest | Emits events to manifest `audit.sink`; no raw PII when `excludes_pii` |
| **Accessibility** | Generic frontend practices | **G5** (optional), WCAG entry in manifest | Implements accessible UI; declares `accessibility.wcag` |
| **Notices** | Template snippets in prompts | GOV-010 + `notices` in manifest | Plain-language eligibility/denial with appeal info |
| **Identity / auth** | Scaffold only | NIST 800-63 refs in profile; synthetic IdP in fixtures | Integrates Login.gov-class flow (synthetic in hackathon) |
| **Policy rules** | Reads worker output | `gov/rules/`, `gov/programs/*/rules/`, fixtures | Loads rule YAML; passes **G2** oracle |
| **Verification** | Invokes `python3 gov/gates/run_all.py --profile … --target <app_dir>` | Implements gates G1–G9 + runner | Must pass gates before ship |
| **Accountability** | Detects policy/eligibility regressions, auto-fixes rules/code, **emits** `accountability/*.json` per incident | Defines schema, disclosure policy, **G9** gate, redaction CLI contract | Stores records under `accountability/`; dashboard consumes redacted views |
| **Disclosure / audience** | Runs `redact.py` before publishing status to agency or public | `profile/disclosure_policy.yaml`, `x-audience` on schema fields | Never publishes raw canonical records citizen-facing |
| **Approvals** | May attach agent actions to timeline | Requires `approvals[]` roles in schema | Agency COR / program owner acknowledges impact |

**Operating model:** the **agency** contracts a **vendor** to build and operate the factory. **Caseworkers** use **generated apps**. When policy changes break eligibility (F6), the factory core detects (G2), fixes, and writes an accountability record; the **vendor** redacts and publishes; the **agency** receives the agency-tier view.

**Rule of thumb:** the factory **runs** the pipeline and **documents** incidents; the gov pack **defines and gates** accountability; the generated app **hosts** runtime behavior and accountability artifacts.

## Connecting to a core

Whatever pipeline lands on `main`, wire it with three calls (see `gov/adapter/README.md`):

1. **inject** — before each agent stage (`plan`, `build`, `review`, `repair`), fetch prompt text via `python3 -m gov.adapter inject --stage …` and prepend to the core’s system prompt.
2. **check** — after build (and after repair), run `python3 -m gov.adapter check --target <app_dir>` with an optional `adapter.yaml` if manifests/logs are not at the default paths. Use `--format markdown` for automated fixer feedback.
3. **events** — stream the same canonical JSONL event shape (`gate_result`, accountability lifecycle) from the core logger or gate runner so `gov/demo/` dashboards stay core-agnostic.

The adapter normalizes foreign manifest/log layouts; gates always see the canonical view.