# Factory inject: e-signature

## Spec

- Declare `e-signature` and which procedures require a signature.
- Include `signature_completed` in `audit.events`.

## Develop

- Mock sign pad; persist only a signature reference id, not raw image bytes in logs.

## Review

- Audit contains signature completion without image payloads in log files.
