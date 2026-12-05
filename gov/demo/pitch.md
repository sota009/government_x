# CivicWorks pitch notes

## Who pays

State agencies, eligibility vendors, and integrators who want a factory that ships compliant apps, not a single vertical SKU. Revenue shape: pack license plus per-run check automation, next to existing modernization spend. [UNVERIFIED: buyers will pay for check packs without owning the core factory repo.]

## Likely judge questions

**1. You are not showing a citizen-facing product. What are we buying?**
The government pack adds policy instructions, an app settings contract, automated compliance checks, and fixtures on top of a factory core. Each generated gov app clears the same checks before deploy.

**2. How is this different from generic model guardrails?**
Checks run as commands against the built app folder with JSON findings. Built-in demo failures show fail, repair, pass on synthetic artifacts. Later checks cover reuse, program boundaries, assistant safety, and public incident disclosure.

**3. Where does accountability live?**
In context. Any failed check or log line opens an Explain drawer with the same JSON record, audience masking, and exports. The sample log includes a synthetic policy change and a blocked public draft.

**4. Will this work outside benefits?**
Run two is a certificate request built from a swapped request file with the same pack. Once-only benefits is one example output, not the product boundary.

## Claims to verify before pitching

- [UNVERIFIED] Eligibility vendors or SI primes will fund a gov check pack separate from their core dev tools.
- [UNVERIFIED] A personal assistant API passes agency security review.
- [METRIC: gate_pass_rate] From factory runs with the gate runner, not this sample log alone.
- [METRIC: time_to_green_after_seed_fail] From live demo timing.