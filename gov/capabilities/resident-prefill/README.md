# Once-only resident profile

Verified name, date of birth, and address live on a shared resident base (mocked). Later procedures prefill those fields when the resident grants consent.

Each reuse must record provenance and respect purpose limitation.

**Manifest block:** `resident_prefill`.

**Automated checks:** provenance on `field_reused` events; consent purpose matches `data_used` events.
