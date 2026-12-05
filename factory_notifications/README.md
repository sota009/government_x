# Factory notifications

This module is separate from application and general notifications. It defines
`recovery_handoff`, `dev_verification_failed`, and `production_deployed`.
Construct `Event` with the GitHub `owner/repo`, stable Actions run ID (not the
attempt number), full lowercase commit SHA, and at least one relevant issue or
PR number. Canonical issue/PR, run and commit links are constructed from these
validated identifiers rather than accepting arbitrary URLs.

Call `notify(event, webhook, ledger)` with `FACTORY_SLACK_WEBHOOK_URL` as the
webhook. Ignore its return value when deciding the repair, verification or
release result. Guard event construction and the call itself so invalid input or
an unexpected error cannot change the business result. Network timeout is five seconds. No Slack response from a
person is awaited and the URL is never logged by this module.

The SQLite ledger must reside on durable storage shared by all producers and
reruns, with working SQLite locks. The `(repository, run_id, kind)` claim is
atomic and committed before delivery. A failed attempt or crash will not retry.
This is at-most-once attempt, not guaranteed delivery: it deliberately prefers
a missed message over a duplicate. Retain the ledger for as long as reruns are
possible. An unavailable ledger or invalid webhook fails closed. An ephemeral
Actions runner path cannot deduplicate reruns and must not be used as a ledger.

## Producer contract and current limitations

* `recovery_handoff` means the recovery agent actually took over after the
  repair limit. The current `repair` loop hands off to a human and must not
  emit this event. PR #35 detects that human handoff and records lessons, but
  its repair incident does not provide an Actions run ID or establish a recovery
  agent takeover. Detection alone is not evidence for this event.
* `dev_verification_failed` requires evidence that a selected PR's behavioral
  check ran and failed on dev. Deploy and setup failures alone are not this
  event. In both main and proposed PR #34, verdict `results` distinguish
  `failed` from `undefined` and `not-run`. A changed dev target voids the
  verdict and must not emit a behavioral failure event.
* `production_deployed` requires successful production deployment after the
  release verification gate, not an attempted deployment or dev deployment.
  Include all relevant selected PRs.

No producer is wired yet. The repository has no configured durable ledger
shared across Actions jobs and reruns, and the recovery producer is not yet
established. Wiring an ephemeral SQLite file would falsely claim rerun
idempotence. Provision a suitable ledger and integrate the producers before
expecting messages. The secret alone does not enable notifications.
