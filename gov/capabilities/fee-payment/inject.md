# Factory inject: fee-payment

## Spec

- Declare `fee-payment` and fee quote flow copy.
- List `fee_quoted` and `payment_completed` under `audit.events`.

## Develop

- Use synthetic payment tokens only.
- Never log full card numbers.

## Review

- Payment state transitions appear in audit.
- Log scan shows no card-like number sequences.
