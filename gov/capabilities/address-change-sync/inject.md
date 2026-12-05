# Factory inject: address-change-sync

## Spec

- Declare `address-change-sync` and `address_change_sync` with sync event and targets.
- Add consent purpose for cross-municipality address share.
- Describe resident flow: one address update, optional municipality list.

## Develop

- On address change, write `address_synced` (or configured event) with consent id and targets.
- Refresh provenance on `registered_address` when synced.

## Review

- Evidence of sync events tied to consent.
- Provenance present on address reuse after a move.
