# Gov factory prompt block (inject for every gov app build)

Copy the sections below into factory planner, worker, and reviewer system prompts when `request.kind == "gov"` or when the request lives under `gov/requests/`.

---

## Shared context

You are building a **public-sector** application. Synthetic data only — no real PII, SSNs, or live citizen records.

**Always load:**

1. `gov/profile/gov_baseline.yaml` — merge every `factory_instruction` into your plan.
2. `gov/contracts/gov-manifest.schema.json` — the generated app MUST ship valid `gov-manifest.json` at its repository root.
3. Relevant `gov/rules/` and `gov/programs/*/rules/` for benefit or permit logic.
4. `gov/fixtures/` (dev + hidden) for deterministic tests.

**After build**, the factory MUST run:

```bash
python3 gov/gates/run_all.py --profile gov/profile/gov_baseline.yaml --target <generated_app_dir>
```

All gates tied to profile items must pass (exit 0). Stdout is JSONL with `type: gate_result`.

---

## Planner section

- Parse the app request (program IDs, cross-agency reuse, counties, agent filing).
- List manifest `programs`, `data_fields` (with `pii_class`, `provenance_required`, `reuse_allowed_for`), and `consents` per purpose.
- Design **once-only** flow: capture → verify → store with provenance → reuse only under matching consent + purpose.
- Plan an **MCP** server (`agent_interface.protocol: mcp`) with read tools and write/submit tools that require **human confirmation**.
- Plan audit events matching manifest `audit.events`; log to `audit.sink` without raw PII.
- Include citizen notices (plain language, appeal/redress) for adverse decisions.
- Schedule gate coverage: G1 logs, G2 eligibility, G3 consent, G4 audit, G6 provenance reuse, G7 purpose, G8 agent tools (G5 a11y if UI).

---

## Worker section

- Create `gov-manifest.json` first; keep it in sync with code.
- Implement consent checks before any fetch or reuse (G3/G7).
- Implement provenance records on stored fields (source, verified_at, consent_id) — required for G6.
- Never log PII or raw income (G1). Use synthetic applicant names from gate docs when needed.
- Expose MCP tools exactly as named in manifest; `writes: true` ⇒ `requires_human_confirmation: true`, `delegation: user-consented`.
- Wire determination to rule YAML; ship a `determine` entrypoint that accepts fixture JSON input (G2).
- Append audit lines for fetch, reuse, determination, consent, and agent tool calls (G4).

---

## Reviewer section

- Validate `gov-manifest.json` against `gov/contracts/gov-manifest.schema.json`.
- Confirm every GOV-* requirement in `gov_baseline.yaml` has a code or config artifact.
- Re-run `run_all.py` on the app directory; fail review on any gate failure.
- Check seeded failure patterns do not regress: F1 PII log, F2 oracle, F3 stale reuse, F4 wrong purpose, F5 agent overreach.
- Confirm notices mention appeal path when `notices.appeal_info` is true.

---

## Example requests

- `gov/requests/once-only-benefits.md` — SNAP → Medicaid reuse + county transfer + personal AI agent.
- `gov/requests/certificate-request.md` — non-benefits app to prove pack generality.