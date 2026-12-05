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
| **Verification** | Invokes `python3 gov/gates/run_all.py --profile … --target <app_dir>` | Implements gates G1–G8 + runner | Must pass gates before ship |

**Rule of thumb:** the factory **runs** the pipeline; the gov pack **constrains** what any gov app must be; the generated app **is** the citizen-facing service (including its MCP server).