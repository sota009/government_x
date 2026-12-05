# Factory notifications

Factory notifications are separate from application and general notifications.
They use three event kinds: `recovery_handoff`, `dev_verification_failed`, and
`production_deployed`. Every event requires a PR number. A recovery event also
requires an issue number. Each event carries the repository, stable Actions run
ID, and full commit SHA. The module constructs GitHub issue, PR, run, and commit
links from validated identifiers.

## Release notifications

The release workflow has two isolated notification jobs. They run only for the
main branch and have `contents: write`. Release and verification jobs retain
their existing read-only permissions. The notification jobs use
`FACTORY_SLACK_WEBHOOK_URL` and the job token. The secret must be configured at
the repository level. A missing secret, denied permission, unavailable GitHub
API, invalid input, or failed Slack request does not change the release result.
No person is asked to reply.

A dev notification requires a failed verification step and a verdict for this
commit and selected PR set, with an actual failed behavioral check. A dev deploy
failure, missing check, missing verdict, setup failure, network failure without
an HTTP response, or void verdict does not qualify. The notification job reads
an attempt-specific verdict artifact, so a rerun cannot reuse an earlier
attempt's failure. If only the dev notification job is rerun, the new attempt
has no corresponding verdict artifact because the dev job did not run again.
The notification job cannot send that alert. A production notification requires
the production job to succeed after the existing verification gate. It includes
every selected PR.

The workflow claims `refs/tags/factory-notifications/<run-id>/<kind>` through
GitHub create-ref, pointing to the existing release commit. The name contains no
secret. GitHub run IDs remain stable when a run is re-executed. Creating the same
ref is atomic, so concurrent attempts and reruns cannot both claim it. A 409 or
422 is treated as a duplicate only if a read confirms the exact ref and commit.
Other errors fail closed. Tags are visible in the repository and accumulate.
They do not create branches. Protect them from deletion or updates by other
actors and retain them while reruns are possible. If another actor deletes a
marker, a rerun can send a duplicate. A conflicting marker pointing to another
commit suppresses delivery and is not treated as success. Repository rulesets
can prevent the job token from creating tags; in that case notifications are
unavailable. The token has repository-wide contents write during the two small
notification jobs, not namespace-limited permission. These jobs use pinned
GitHub actions and do not run the deployed app or Cloudflare tools.

The claim is committed before Slack is called. This gives at-most-once attempts,
not guaranteed delivery. A crash, transient webhook failure, or timeout after
the claim can permanently lose a message. A timeout is ambiguous: Slack may
have received the message even when the sender did not receive a response.
Rerunning the same run and event kind will see the claim and will not retry the
message, regardless of whether Slack received it. Deleting the claim to force a
retry can produce a duplicate. The webhook call has a five-second timeout.
Tag creation, Slack delivery, and recovery after a rerun still require verification in the
actual repository after review and deployment. Tests use a simulated GitHub API.
No refs or deployments were created by these tests.

## Recovery handoff

`recovery_handoff` means the incident agent (`resilience/`) took over after the
repair loop posted `<!-- factory-repair-handoff -->`. The repair loop itself does
not send this notification.

During each cycle, when an open fix issue has our handoff marker, the agent
records a `repair-exhausted` incident, resolves the PR's matching `pr-checks`
workflow run for the failed head SHA, and calls `factory_notifications.recovery`.
Delivery uses the SQLite ledger under the resilience state directory
(`factory-notifications.sqlite`). The same dedupe and non-blocking rules apply:
a missing `FACTORY_SLACK_WEBHOOK_URL`, a failed send, or an unavailable ledger
does not change the incident outcome.

## Local use

`notify(event, webhook, ledger)` supports SQLite for producers that already
have durable shared storage with SQLite locks. Its ledger must persist across
all producers and reruns. An ephemeral Actions runner path is not sufficient.
Callers must guard event construction and ignore delivery results so notification
errors cannot alter the operation result. Both the SQLite and GitHub claim paths
prefer a missed message over a duplicate.
