# Gov pack pitch notes

## Who pays

State agencies, eligibility system vendors, and gov-tech integrators who buy a **factory that ships compliant apps**, not a single vertical SKU. Revenue shape: pack license + per-run or per-deployment gate CI, adjacent to existing modernization spend. [UNVERIFIED: buyers will pay for gate packs without owning the core factory repo.]

## Likely judge questions

**1. You are not showing a citizen-facing product. What are we buying?**
The government pack layers policy instructions, `gov-manifest.json` contracts, gates G1–G8, and domain fixtures on top of someone else's factory core. Any generated gov app must pass the same checks before deploy.

**2. How is this different from generic LLM guardrails?**
Gates are executable: `python3 -m gate <id> --target <app_dir>` with JSON findings. Seeded F1–F5 prove fail → factory repair → pass on synthetic artifacts. G6–G8 cover once-only reuse, purpose limitation, and MCP agent interfaces.

**3. Will this work outside benefits?**
The monitor's second run is a certificate-request app built from a swapped request with the same pack. ClearPath-style once-only flows are one example output, not the product boundary.

## Claims to verify before pitching

- [UNVERIFIED] Eligibility vendors or SI primes will fund a gov gate pack separately from their core dev tools.
- [UNVERIFIED] MCP as the citizen-agent surface is acceptable to agency security review.
- [METRIC: gate_pass_rate] From factory runs with `run_all.py`, not this sample log alone.
- [METRIC: time_to_green_after_seed_fail] From live demo timing.