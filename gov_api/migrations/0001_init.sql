-- gov_api schema version 1. Synthetic demo data only: no table here may hold real resident data.
-- Applied with `wrangler d1 migrations apply` (or gov_api/local/d1_sqlite.py for local runs).
-- worker.mjs reports healthy only when MAX(gov_api_schema.version) equals its SCHEMA_VERSION.

CREATE TABLE gov_api_schema (
  version INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE consents (
  consent_id TEXT PRIMARY KEY,
  persona_id TEXT NOT NULL,
  procedure_id TEXT NOT NULL,
  purpose TEXT NOT NULL,
  scopes TEXT NOT NULL,
  granted_at TEXT NOT NULL,
  revoked_at TEXT
);

-- At most one active consent per resident and procedure; concurrent grants cannot both win.
CREATE UNIQUE INDEX consents_one_active
  ON consents (persona_id, procedure_id) WHERE revoked_at IS NULL;

CREATE TABLE submissions (
  persona_id TEXT NOT NULL,
  idempotency_key TEXT NOT NULL,
  procedure_id TEXT NOT NULL,
  selections TEXT NOT NULL,
  consent_id TEXT NOT NULL,
  confirmation_code TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('prepared', 'submitted')),
  receipt_number TEXT UNIQUE,
  result TEXT,
  prepared_at TEXT NOT NULL,
  submitted_at TEXT,
  PRIMARY KEY (persona_id, idempotency_key)
);

CREATE TABLE resident_fields (
  persona_id TEXT NOT NULL,
  field TEXT NOT NULL,
  scope TEXT NOT NULL,
  value TEXT NOT NULL,
  source_receipt TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (persona_id, field)
);

CREATE TABLE audit_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  persona_id TEXT NOT NULL,
  event TEXT NOT NULL,
  tool TEXT NOT NULL,
  procedure_id TEXT NOT NULL,
  purpose TEXT NOT NULL,
  ref TEXT NOT NULL,
  human_confirmation INTEGER NOT NULL,
  at TEXT NOT NULL
);

INSERT INTO gov_api_schema (version) VALUES (1);
