# Factory inject: notifications

## Spec

- Declare `notifications`, channels, and templates at a high level.
- Add `notification_sent` to `audit.events`.

## Develop

- Log notification sends with case id and channel, not full message body PII.

## Review

- Audit trail shows sends on status changes.
