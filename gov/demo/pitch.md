# Gov pack pitch notes

## Who pays

State agencies, eligibility vendors, and integrators who want a **factory that ships compliant apps**, not a single vertical SKU. Revenue shape: pack license plus per-run gate CI, next to existing modernization spend. [UNVERIFIED: buyers will pay for gate packs without owning the core factory repo.]

## Likely judge questions

**1. You are not showing a citizen-facing product. What are we buying?**
The government pack adds policy instructions, `gov-manifest.json` contracts, gates G1–G9, and fixtures on top of a factory core. Each generated gov app clears the same checks before deploy.

**2. How is this different from generic LLM guardrails?**
Gates run as commands: `python3 -m gate <id> --target <app_dir>` with JSON findings. Seeded F1–F5 show fail, repair, pass on synthetic artifacts. G6–G9 cover reuse, purpose limits, MCP interfaces, and disclosure for vendor incident reports.

**3. Where does accountability live if there is no incidents page?**
In context. Any failed gate or log line opens an Explain drawer with the same JSON record, audience masking, and exports. F6 and F7 in the sample log are the synthetic policy and leak examples.

**4. Will this work outside benefits?**
Run two is a certificate request built from a swapped request file with the same pack. Once-only benefits is one example output, not the product boundary.

## Claims to verify before pitching

- [UNVERIFIED] Eligibility vendors or SI primes will fund a gov gate pack separate from their core dev tools.
- [UNVERIFIED] MCP as the citizen-agent surface passes agency security review.
- [METRIC: gate_pass_rate] From factory runs with `run_all.py`, not this sample log alone.
- [METRIC: time_to_green_after_seed_fail] From live demo timing.