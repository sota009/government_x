# National ID sign-in (mocked)

Residents prove who they are with a **mock** national ID flow (Japan My Number or U.S. SSN analog). This is not a real government integration.

The generated app must store only an opaque token tied to verified identity. Raw ID numbers must never appear in logs.

**Manifest block:** `identity_link` (see `manifest-contract.json`).

**Automated checks:** log scan for raw national ID patterns; manifest lists the token field in `data_fields[]`.
