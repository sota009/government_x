// gov_api/worker.mjs - trusted, reusable runtime for the government demo API (Cloudflare Workers + D1).
//
// The generated app declares its service in app/service.json (passed in as env.SERVICE_CONFIG):
// which reviewed procedures it offers and, from contract version 2, a workflow per procedure - the
// title agents see, the scopes of the resident record that may be reused and the derived fields an
// accepted submission stores. This file interprets that declaration inside a fixed envelope:
// every value a client can read or write still comes from the synthetic catalog below. There is
// no app-supplied code, no free-text input, no outbound network call and no real agency.
// Without a valid declaration, release SHA, tokens and migrated database nothing is served.
//
// Bindings: DB (D1), SERVICE_CONFIG, RELEASE_SHA, GOV_DEMO_AGENT_TOKEN_A, GOV_DEMO_AGENT_TOKEN_B.
// Routes:   GET /health (no credentials), GET /resident/status (bearer, read-only dashboard),
//           POST /resident/reset (bearer, clears calling resident demo data only),
//           POST /mcp (MCP Streamable HTTP, stateless, JSON replies).
// Contract and client examples: gov_api/README.md.

const SERVER_NAME = "government-x-gov-api";
const SCHEMA_VERSION = 1;
const CONTRACT_VERSIONS = [1, 2];
const PROTOCOL_VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"];
const MAX_BODY_BYTES = 65536;
const NOTICE = "Synthetic demonstration only. No real agency is contacted and no real personal data is accepted.";

const SCOPES = {
  identity: { title: "本人情報", fields: ["full_name", "birth_date"] },
  address: { title: "住所", fields: ["current_address", "address_since"] },
  household: { title: "世帯", fields: ["household_members"] },
  contact: { title: "連絡方法", fields: ["contact_channel"] },
};

// Reviewed procedures: the envelope a declaration works within. A workflow may narrow the scopes
// (never below `identity`, never beyond required + optional) and choose which of `records` an
// accepted submission stores; it cannot add procedures, scopes, fields, options or values.
// `records` maps a storable field to the reviewed way its value follows from the fixed options.
const PROCEDURES = {
  "move-in": {
    title: "転入届（模擬）",
    description: "Simulated move-in notification at the fictional city counter.",
    purpose: "move-in-registration",
    required_scopes: ["identity", "address"],
    optional_scopes: ["contact"],
    receipt_prefix: "MI",
    selections: {
      new_address: {
        title: "新しい住所",
        options: {
          "addr-mihon-1": "架空市見本町1丁目1番1号（合成データ）",
          "addr-mihon-2": "架空市見本町2丁目2番2号（合成データ）",
        },
      },
      move_in_date: {
        title: "転入日",
        options: { "2027-04-01": "2027-04-01", "2027-04-15": "2027-04-15" },
      },
    },
    records: {
      current_address: (p, chosen) => p.selections.new_address.options[chosen.new_address],
      address_since: (p, chosen) => chosen.move_in_date,
    },
  },
  childbirth: {
    title: "出生届と関連手続き（模擬）",
    description: "Simulated birth registration with the related child allowance request.",
    purpose: "childbirth-registration",
    required_scopes: ["identity", "address", "household"],
    optional_scopes: ["contact"],
    receipt_prefix: "CB",
    selections: {
      newborn: {
        title: "出生した子（合成レコード）",
        options: {
          "newborn-01": "見本 あおい（架空・2027-03-20 生）",
          "newborn-02": "見本 ひかり（架空・2027-03-28 生）",
        },
      },
      child_allowance: {
        title: "児童手当の認定請求",
        options: { apply: "あわせて請求する", skip: "今回は請求しない" },
      },
    },
    records: {
      household_members: (p, chosen, resident) => [...resident.household_members, p.selections.newborn.options[chosen.newborn]],
    },
  },
};

// One fixed synthetic resident per token slot. These are the only "people" in the system.
// English labels for the resident portal only (MCP and storage keep synthetic Japanese records).
const RESIDENT_PORTAL = {
  a: { full_name: "Sample Ichiro (fictional)", sign_in: "My Number (mock sign-in)" },
  b: { full_name: "Trial Futaba (fictional)", sign_in: "My Number (mock sign-in)" },
  "smoke-a": { full_name: "Smoke Test One (fictional)", sign_in: "My Number (mock sign-in)" },
  "smoke-b": { full_name: "Smoke Test Two (fictional)", sign_in: "My Number (mock sign-in)" },
};

const RESIDENTS = {
  a: {
    full_name: "見本 一郎（架空）",
    birth_date: "1990-01-01",
    current_address: "架空市旧町9丁目9番9号（合成データ）",
    address_since: "2020-04-01",
    household_members: ["見本 花子（架空）"],
    contact_channel: "模擬ポータル受信箱 A",
  },
  b: {
    full_name: "試験 二葉（架空）",
    birth_date: "1988-12-31",
    current_address: "架空市元町8丁目8番8号（合成データ）",
    address_since: "2019-10-01",
    household_members: ["試験 三郎（架空）"],
    contact_channel: "模擬ポータル受信箱 B",
  },
  // Residents used only by the automated smoke test (gov_api/smoke.mjs), so that checking a
  // deployment never touches what the two demo residents above have consented to or filed.
  "smoke-a": {
    full_name: "検査 一号（架空・自動検査用）",
    birth_date: "1985-05-05",
    current_address: "架空市検査町1丁目1番（合成データ）",
    address_since: "2018-01-01",
    household_members: ["検査 同居（架空・自動検査用）"],
    contact_channel: "模擬ポータル受信箱 検査1",
  },
  "smoke-b": {
    full_name: "検査 二号（架空・自動検査用）",
    birth_date: "1986-06-06",
    current_address: "架空市検査町2丁目2番（合成データ）",
    address_since: "2018-02-02",
    household_members: ["検査 家族（架空・自動検査用）"],
    contact_channel: "模擬ポータル受信箱 検査2",
  },
};
const SMOKE_TOKEN_CONTEXT = "government-x-gov-api/smoke-token/v1";

const FIELD_SCOPE = {};
for (const [scope, def] of Object.entries(SCOPES)) for (const f of def.fields) FIELD_SCOPE[f] = scope;

// ---------------------------------------------------------------------------------------------
// Configuration guards: nothing below falls back to a default when a binding is missing.

// A declared title: a short plain name. Letters (ASCII, kana, kanji), single spaces, hyphens and
// parentheses only - no digits, dots, slashes, colons or @, so it cannot carry a URL, a token, a
// date or a number. Same class as gov_api/contract.py and service.schema.json.
const TITLE = /^[A-Za-z\u3005\u3041-\u3096\u30a1-\u30fa\u30fb\u30fc\u4e00-\u9fff\uff08\uff09() -]{1,40}$/;
const MANDATORY_SCOPE = "identity";

function exactKeys(value, keys) {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const own = Object.keys(value).sort();
  return own.length === keys.length && own.every((k, i) => k === keys[i]);
}

function distinctFrom(list, allowed, min) {
  return (
    Array.isArray(list) &&
    list.length >= min &&
    list.every((v) => typeof v === "string" && allowed.includes(v)) &&
    new Set(list).size === list.length
  );
}

function scopeEnvelope(p) {
  return [...p.required_scopes, ...p.optional_scopes];
}

// One declared workflow, checked against its procedure's envelope and put in canonical order.
function parseWorkflow(p, wf) {
  if (!exactKeys(wf, ["persist", "reuse", "title"])) return null;
  const { title, reuse, persist } = wf;
  if (typeof title !== "string" || !TITLE.test(title) || title !== title.trim() || title.includes("  ")) return null;
  const envelope = scopeEnvelope(p);
  if (!distinctFrom(reuse, envelope, 1) || !reuse.includes(MANDATORY_SCOPE)) return null;
  const records = Object.keys(p.records);
  if (!distinctFrom(persist, records, 0)) return null;
  // A stored field belongs to a scope; it can only be stored when that scope is in use.
  if (persist.some((f) => !reuse.includes(FIELD_SCOPE[f]))) return null;
  return { title, reuse: envelope.filter((s) => reuse.includes(s)), persist: records.filter((f) => persist.includes(f)) };
}

// Version 1 declares procedures only: each runs its whole reviewed envelope under its fixed title.
function defaultWorkflow(p) {
  return { title: p.title, reuse: scopeEnvelope(p), persist: Object.keys(p.records) };
}

function parseServiceConfig(raw) {
  if (typeof raw !== "string" || raw.length === 0 || raw.length > 4096) return null;
  let doc;
  try {
    doc = JSON.parse(raw);
  } catch {
    return null;
  }
  if (doc === null || typeof doc !== "object" || Array.isArray(doc)) return null;
  const version = doc.version;
  if (!CONTRACT_VERSIONS.includes(version)) return null;
  if (!exactKeys(doc, version === 1 ? ["procedures", "version"] : ["procedures", "version", "workflows"])) return null;
  const list = doc.procedures;
  if (!Array.isArray(list) || list.length === 0 || list.length > Object.keys(PROCEDURES).length) return null;
  for (const id of list) {
    if (typeof id !== "string" || !Object.hasOwn(PROCEDURES, id)) return null;
  }
  if (new Set(list).size !== list.length) return null;
  // Version 2: exactly one workflow per declared procedure, none for any other.
  if (version === 2 && !exactKeys(doc.workflows, [...list].sort())) return null;
  const workflows = {};
  for (const id of list) {
    workflows[id] = version === 1 ? defaultWorkflow(PROCEDURES[id]) : parseWorkflow(PROCEDURES[id], doc.workflows[id]);
    if (!workflows[id]) return null;
  }
  // The text must be the plain spelling of the declaration (same rule as gov_api/contract.py):
  // no repeated keys, no 1.0 for the version, no escaped characters.
  if (raw.replace(/[ \t\n\r]+/g, "") !== JSON.stringify(doc).replace(/ /g, "")) return null;
  return { version, procedures: [...list], workflows };
}

function validToken(value) {
  return typeof value === "string" && /^[\x21-\x7e]{32,256}$/.test(value);
}

function tokensConfigured(env) {
  const a = env.GOV_DEMO_AGENT_TOKEN_A;
  const b = env.GOV_DEMO_AGENT_TOKEN_B;
  return validToken(a) && validToken(b) && a !== b;
}

function releaseSha(env) {
  const sha = env.RELEASE_SHA;
  return typeof sha === "string" && /^[0-9a-f]{40}$/.test(sha) ? sha : null;
}

async function schemaVersion(env) {
  try {
    if (!env.DB) return null;
    const row = await env.DB.prepare("SELECT MAX(version) AS version FROM gov_api_schema").first();
    return row && Number.isInteger(row.version) ? row.version : null;
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------------------------------------
// Helpers

const encoder = new TextEncoder();

async function sha256(text) {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", encoder.encode(text)));
}

function hex(bytes) {
  return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function equalBytes(x, y) {
  let diff = x.length ^ y.length;
  for (let i = 0; i < x.length && i < y.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}

function randomId(prefix, bytes) {
  const alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
  const buf = crypto.getRandomValues(new Uint8Array(bytes));
  return prefix + [...buf].map((b) => alphabet[b % 32]).join("");
}

// Bearer for the smoke-test resident that belongs to a demo token: HMAC-SHA256 keyed with that
// token. Whoever holds the demo token (the deploy job) can derive it; the reverse is not possible.
async function smokeToken(token) {
  const key = await crypto.subtle.importKey("raw", encoder.encode(token), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return "smoke_" + hex(new Uint8Array(await crypto.subtle.sign("HMAC", key, encoder.encode(SMOKE_TOKEN_CONTEXT))));
}

// Which synthetic resident the bearer token stands for. Every candidate is always compared, on
// digests, so timing does not reveal which one (or how much of one) matched.
async function authenticate(request, env) {
  const header = request.headers.get("authorization") || "";
  const match = /^Bearer ([\x21-\x7e]{1,512})$/.exec(header);
  const presented = await sha256("token:" + (match ? match[1] : ""));
  const candidates = [
    ["a", env.GOV_DEMO_AGENT_TOKEN_A],
    ["b", env.GOV_DEMO_AGENT_TOKEN_B],
    ["smoke-a", await smokeToken(env.GOV_DEMO_AGENT_TOKEN_A)],
    ["smoke-b", await smokeToken(env.GOV_DEMO_AGENT_TOKEN_B)],
  ];
  const matched = [];
  for (const [slot, token] of candidates) {
    if (equalBytes(presented, await sha256("token:" + token))) matched.push(slot);
  }
  return match && matched.length === 1 ? matched[0] : null;
}

// Opaque storage key for a resident. Derived here from the token slot, never taken from the
// client and never part of any response.
async function personaId(slot) {
  return "p_" + hex(await sha256(`${SERVER_NAME}/persona/v1/${slot}`)).slice(0, 40);
}

function json(status, body, headers = {}) {
  return new Response(body === null ? null : JSON.stringify(body), {
    status,
    headers: {
      ...(body === null ? {} : { "content-type": "application/json; charset=utf-8" }),
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
      ...headers,
    },
  });
}

function rpcResult(id, result) {
  return json(200, { jsonrpc: "2.0", id, result });
}

function rpcError(id, code, message, status = 200) {
  return json(status, { jsonrpc: "2.0", id, error: { code, message } });
}

class ToolError extends Error {
  constructor(code, message, data) {
    super(message);
    this.code = code;
    this.data = data;
  }
}

function fail(code, message, data) {
  throw new ToolError(code, message, data);
}

// ---------------------------------------------------------------------------------------------
// Argument checks. Every tool rejects unknown or mistyped arguments.

function checkArgs(args, spec) {
  if (args === undefined) args = {};
  if (args === null || typeof args !== "object" || Array.isArray(args)) fail("invalid_arguments", "arguments must be an object");
  for (const key of Object.keys(args)) {
    if (!Object.hasOwn(spec, key)) fail("invalid_arguments", `unknown argument: ${key.slice(0, 40)}`);
  }
  for (const key of Object.keys(spec)) {
    if (!Object.hasOwn(args, key)) fail("invalid_arguments", `missing argument: ${key}`);
  }
  return args;
}

function procedureFor(ctx, id) {
  if (typeof id !== "string" || !ctx.config.procedures.includes(id)) {
    fail("unknown_procedure", "procedure_id is not offered by this service");
  }
  return PROCEDURES[id];
}

function requireConfirmed(value) {
  if (value !== true) {
    fail("confirmation_required", "the resident must confirm this action: ask them, then resend with resident_confirmed: true");
  }
}

const IDEMPOTENCY_KEY = /^[A-Za-z0-9._:-]{8,128}$/;

// The scopes a consent for this procedure must and may cover under the declared workflow.
function consentTerms(config, id) {
  const p = PROCEDURES[id];
  const { reuse } = config.workflows[id];
  return {
    allowed: reuse,
    required: p.required_scopes.filter((s) => reuse.includes(s)),
    optional: p.optional_scopes.filter((s) => reuse.includes(s)),
  };
}

function titleOf(config, id) {
  return Object.hasOwn(config.workflows, id) ? config.workflows[id].title : PROCEDURES[id].title;
}

function describeProcedure(config, id) {
  const p = PROCEDURES[id];
  const terms = consentTerms(config, id);
  return {
    procedure_id: id,
    title: titleOf(config, id),
    description: p.description,
    consent: {
      purpose: p.purpose,
      required_scopes: terms.required,
      optional_scopes: terms.optional,
      scope_fields: Object.fromEntries(terms.allowed.map((s) => [s, SCOPES[s].fields])),
    },
    records: config.workflows[id].persist,
    selections: Object.fromEntries(
      Object.entries(p.selections).map(([key, sel]) => [
        key,
        { title: sel.title, options: Object.entries(sel.options).map(([value, label]) => ({ id: value, label })) },
      ]),
    ),
  };
}

function consentView(row) {
  return {
    consent_id: row.consent_id,
    procedure_id: row.procedure_id,
    purpose: row.purpose,
    scopes: JSON.parse(row.scopes),
    status: row.revoked_at ? "revoked" : "active",
    granted_at: row.granted_at,
    revoked_at: row.revoked_at,
  };
}

async function activeConsent(ctx, procedureId) {
  return ctx.db
    .prepare("SELECT * FROM consents WHERE persona_id = ? AND procedure_id = ? AND revoked_at IS NULL")
    .bind(ctx.persona, procedureId)
    .first();
}

// Fields the resident agreed to share: the fixed synthetic record, overlaid with what earlier
// accepted submissions stored (which is what survives across connections).
async function resolveFields(ctx, scopes) {
  const stored = await ctx.db
    .prepare("SELECT field, value, source_receipt, updated_at FROM resident_fields WHERE persona_id = ?")
    .bind(ctx.persona)
    .all();
  const overlay = new Map(stored.results.map((r) => [r.field, r]));
  const out = [];
  for (const scope of Object.keys(SCOPES)) {
    if (!scopes.includes(scope)) continue;
    for (const field of SCOPES[scope].fields) {
      const row = overlay.get(field);
      out.push(
        row
          ? { field, scope, value: JSON.parse(row.value), source: "receipt", source_receipt: row.source_receipt, updated_at: row.updated_at }
          : { field, scope, value: RESIDENTS[ctx.slot][field], source: "synthetic-resident-record" },
      );
    }
  }
  return out;
}

// The scopes of a stored consent that count under the declaration in force now: never more than
// the workflow reuses, even for a consent granted while a wider declaration was deployed. A
// consent that no longer covers a required scope cannot be used until it is granted again.
function usableScopes(ctx, procedureId, consent) {
  const terms = consentTerms(ctx.config, procedureId);
  const granted = JSON.parse(consent.scopes);
  const missing = terms.required.filter((s) => !granted.includes(s));
  if (missing.length) {
    fail("missing_required_scope", "the active consent does not cover every scope this procedure requires; revoke it and grant consent again", {
      missing_scopes: missing,
      consent_id: consent.consent_id,
    });
  }
  return terms.allowed.filter((s) => granted.includes(s));
}

// What an accepted submission records for later reuse: the fields the workflow persists, and of
// those only the ones whose scope the resident's consent covers.
function derivedFields(ctx, procedureId, selections, scopes) {
  const p = PROCEDURES[procedureId];
  return ctx.config.workflows[procedureId].persist
    .filter((field) => scopes.includes(FIELD_SCOPE[field]))
    .map((field) => ({ field, value: p.records[field](p, selections, RESIDENTS[ctx.slot]) }));
}

function officeResult(procedureId, selections) {
  const result = { status: "accepted", office: "架空市 模擬窓口", simulated: true, notice: NOTICE };
  if (procedureId === "childbirth") {
    result.related = [{ procedure: "child-allowance", status: selections.child_allowance === "apply" ? "received" : "not_requested" }];
  }
  return result;
}

function receiptView(ctx, row) {
  const p = PROCEDURES[row.procedure_id];
  const selections = JSON.parse(row.selections);
  return {
    receipt_number: row.receipt_number,
    procedure_id: row.procedure_id,
    title: titleOf(ctx.config, row.procedure_id),
    status: "submitted",
    submitted_at: row.submitted_at,
    selections: Object.fromEntries(
      Object.entries(selections).map(([key, value]) => [key, { id: value, label: p.selections[key].options[value] }]),
    ),
    result: JSON.parse(row.result),
  };
}

const AUDIT_SQL =
  "INSERT INTO audit_events (persona_id, event, tool, procedure_id, purpose, ref, human_confirmation, at) " +
  "SELECT ?, ?, ?, ?, ?, ?, ?, ? WHERE ";

// ---------------------------------------------------------------------------------------------
// Tools

const TOOLS = {
  list_procedures: {
    description:
      "List the simulated procedures this service offers, with the consent (purpose and scopes) each needs and the fixed options a submission may select.",
    readOnly: true,
    properties: {},
    async run(ctx, raw) {
      checkArgs(raw, {});
      return { procedures: ctx.config.procedures.map((id) => describeProcedure(ctx.config, id)), notice: NOTICE };
    },
  },

  get_consent_status: {
    description: "Show the resident's consents (active and revoked) for the offered procedures.",
    readOnly: true,
    properties: {},
    async run(ctx, raw) {
      checkArgs(raw, {});
      const rows = await ctx.db
        .prepare("SELECT * FROM consents WHERE persona_id = ? ORDER BY granted_at DESC, consent_id LIMIT 50")
        .bind(ctx.persona)
        .all();
      return { consents: rows.results.map(consentView) };
    },
  },

  grant_consent: {
    description:
      "Record the resident's explicit consent to use the listed scopes of their record for one procedure's purpose. Show the purpose and scopes to the resident first; requires resident_confirmed: true.",
    properties: {
      procedure_id: { type: "string" },
      purpose: { type: "string", description: "Must equal the purpose shown by list_procedures." },
      scopes: { type: "array", items: { type: "string", enum: Object.keys(SCOPES) }, uniqueItems: true },
      resident_confirmed: { type: "boolean" },
    },
    async run(ctx, raw) {
      const args = checkArgs(raw, this.properties);
      const p = procedureFor(ctx, args.procedure_id);
      if (args.purpose !== p.purpose) fail("purpose_mismatch", "purpose does not match this procedure");
      const { allowed, required } = consentTerms(ctx.config, args.procedure_id);
      const scopes = args.scopes;
      if (!Array.isArray(scopes) || scopes.some((s) => typeof s !== "string" || !allowed.includes(s)) || new Set(scopes).size !== scopes.length) {
        fail("invalid_scope", "scopes must be distinct scopes this procedure may use", { allowed_scopes: allowed });
      }
      const missing = required.filter((s) => !scopes.includes(s));
      if (missing.length) fail("missing_required_scope", "consent must cover every required scope", { missing_scopes: missing });
      requireConfirmed(args.resident_confirmed);

      const canonical = JSON.stringify(allowed.filter((s) => scopes.includes(s)));
      const consentId = randomId("cns_", 16);
      const now = new Date().toISOString();
      await ctx.db.batch([
        ctx.db
          .prepare("INSERT OR IGNORE INTO consents (consent_id, persona_id, procedure_id, purpose, scopes, granted_at) VALUES (?, ?, ?, ?, ?, ?)")
          .bind(consentId, ctx.persona, args.procedure_id, p.purpose, canonical, now),
        ctx.db
          .prepare(AUDIT_SQL + "EXISTS (SELECT 1 FROM consents WHERE consent_id = ?)")
          .bind(ctx.persona, "consent_granted", "grant_consent", args.procedure_id, p.purpose, consentId, 1, now, consentId),
      ]);
      const row = await activeConsent(ctx, args.procedure_id);
      if (!row) fail("conflict", "consent changed concurrently; retry");
      if (row.scopes !== canonical) {
        fail("consent_conflict", "a consent with different scopes is active for this procedure; revoke it first", {
          consent_id: row.consent_id,
          scopes: JSON.parse(row.scopes),
        });
      }
      return { consent: consentView(row), created: row.consent_id === consentId };
    },
  },

  revoke_consent: {
    description:
      "Revoke a consent. Stored fields can no longer be reused for that procedure and pending submissions cannot be sent. Requires resident_confirmed: true.",
    idempotent: true,
    properties: { consent_id: { type: "string" }, resident_confirmed: { type: "boolean" } },
    async run(ctx, raw) {
      const args = checkArgs(raw, this.properties);
      if (typeof args.consent_id !== "string" || !/^cns_[0-9A-Z]{16}$/.test(args.consent_id)) fail("invalid_arguments", "consent_id is malformed");
      requireConfirmed(args.resident_confirmed);
      const now = new Date().toISOString();
      await ctx.db.batch([
        ctx.db
          .prepare("UPDATE consents SET revoked_at = ? WHERE persona_id = ? AND consent_id = ? AND revoked_at IS NULL")
          .bind(now, ctx.persona, args.consent_id),
        ctx.db
          .prepare(
            "INSERT INTO audit_events (persona_id, event, tool, procedure_id, purpose, ref, human_confirmation, at) " +
              "SELECT persona_id, 'consent_revoked', 'revoke_consent', procedure_id, purpose, consent_id, 1, ? FROM consents " +
              "WHERE persona_id = ? AND consent_id = ? AND revoked_at = ?",
          )
          .bind(now, ctx.persona, args.consent_id, now),
      ]);
      const row = await ctx.db
        .prepare("SELECT * FROM consents WHERE persona_id = ? AND consent_id = ?")
        .bind(ctx.persona, args.consent_id)
        .first();
      if (!row) fail("not_found", "no such consent");
      return { consent: consentView(row) };
    },
  },

  get_reusable_fields: {
    description:
      "Return the resident's stored fields that an active consent allows reusing for the given procedure, with where each value came from.",
    properties: { procedure_id: { type: "string" } },
    async run(ctx, raw) {
      const args = checkArgs(raw, this.properties);
      const p = procedureFor(ctx, args.procedure_id);
      const consent = await activeConsent(ctx, args.procedure_id);
      if (!consent) fail("consent_required", "no active consent for this procedure; use grant_consent first");
      const scopes = usableScopes(ctx, args.procedure_id, consent);
      const now = new Date().toISOString();
      await ctx.db
        .prepare(AUDIT_SQL + "1 = 1")
        .bind(ctx.persona, "data_used", "get_reusable_fields", args.procedure_id, p.purpose, consent.consent_id, 0, now)
        .run();
      return {
        procedure_id: args.procedure_id,
        purpose: p.purpose,
        consent_id: consent.consent_id,
        fields: await resolveFields(ctx, scopes),
      };
    },
  },

  prepare_submission: {
    description:
      "Prepare a submission from fixed options and return exactly what would be sent, plus a confirmation_code. Nothing is sent yet: show the preview to the resident, then call submit_application.",
    idempotent: true,
    properties: {
      procedure_id: { type: "string" },
      selections: { type: "object", description: "One option id per selection listed by list_procedures." },
      idempotency_key: { type: "string", pattern: IDEMPOTENCY_KEY.source, description: "Client-chosen key; reuse it to retry the same submission." },
    },
    async run(ctx, raw) {
      const args = checkArgs(raw, this.properties);
      const p = procedureFor(ctx, args.procedure_id);
      if (typeof args.idempotency_key !== "string" || !IDEMPOTENCY_KEY.test(args.idempotency_key)) {
        fail("invalid_arguments", "idempotency_key must be 8-128 characters of A-Z a-z 0-9 . _ : -");
      }
      const chosen = checkArgs(args.selections, p.selections);
      const selections = {};
      for (const [key, sel] of Object.entries(p.selections)) {
        if (typeof chosen[key] !== "string" || !Object.hasOwn(sel.options, chosen[key])) {
          fail("invalid_selection", `selection '${key}' must be one of the listed option ids`, { allowed: Object.keys(sel.options) });
        }
        selections[key] = chosen[key];
      }
      const consent = await activeConsent(ctx, args.procedure_id);
      if (!consent) fail("consent_required", "no active consent for this procedure; use grant_consent first");
      const scopes = usableScopes(ctx, args.procedure_id, consent);

      const canonical = JSON.stringify(selections);
      const now = new Date().toISOString();
      await ctx.db
        .prepare(
          "INSERT INTO submissions (persona_id, idempotency_key, procedure_id, selections, consent_id, confirmation_code, status, prepared_at) " +
            "VALUES (?, ?, ?, ?, ?, ?, 'prepared', ?) ON CONFLICT (persona_id, idempotency_key) DO NOTHING",
        )
        .bind(ctx.persona, args.idempotency_key, args.procedure_id, canonical, consent.consent_id, randomId("cnf_", 16), now)
        .run();
      // A draft prepared under a consent that was since revoked follows the resident's new consent
      // for the same procedure. Only this exact draft: a call for another procedure or other
      // content must never move a draft onto a consent given for a different purpose.
      await ctx.db
        .prepare(
          "UPDATE submissions SET consent_id = ? WHERE persona_id = ? AND idempotency_key = ? AND status = 'prepared' " +
            "AND procedure_id = ? AND selections = ? AND consent_id <> ?",
        )
        .bind(consent.consent_id, ctx.persona, args.idempotency_key, args.procedure_id, canonical, consent.consent_id)
        .run();
      const row = await ctx.db
        .prepare("SELECT * FROM submissions WHERE persona_id = ? AND idempotency_key = ?")
        .bind(ctx.persona, args.idempotency_key)
        .first();
      if (!row || row.procedure_id !== args.procedure_id || row.selections !== canonical) {
        fail("idempotency_conflict", "this idempotency_key was already used for a different submission");
      }
      const base = { idempotency_key: args.idempotency_key, confirmation_code: row.confirmation_code };
      if (row.status === "submitted") return { ...base, status: "submitted", receipt: receiptView(ctx, row) };
      return {
        ...base,
        status: "prepared",
        requires_resident_confirmation: true,
        preview: {
          procedure_id: args.procedure_id,
          title: titleOf(ctx.config, args.procedure_id),
          purpose: p.purpose,
          consent_id: consent.consent_id,
          selections: Object.fromEntries(Object.entries(selections).map(([k, v]) => [k, { id: v, label: p.selections[k].options[v] }])),
          fields_to_send: await resolveFields(ctx, scopes),
          will_record: derivedFields(ctx, args.procedure_id, selections, scopes),
          recipient: "架空市 模擬窓口",
        },
        notice: NOTICE,
      };
    },
  },

  submit_application: {
    description:
      "Send a prepared submission to the simulated counter. Requires the confirmation_code from prepare_submission and resident_confirmed: true after the resident has seen the preview. Repeating the call returns the same receipt.",
    idempotent: true,
    properties: {
      idempotency_key: { type: "string", pattern: IDEMPOTENCY_KEY.source },
      confirmation_code: { type: "string" },
      resident_confirmed: { type: "boolean" },
    },
    async run(ctx, raw) {
      const args = checkArgs(raw, this.properties);
      if (typeof args.idempotency_key !== "string" || !IDEMPOTENCY_KEY.test(args.idempotency_key)) fail("invalid_arguments", "idempotency_key is malformed");
      if (typeof args.confirmation_code !== "string" || !/^cnf_[0-9A-Z]{16}$/.test(args.confirmation_code)) fail("invalid_arguments", "confirmation_code is malformed");
      requireConfirmed(args.resident_confirmed);

      const select = ctx.db.prepare("SELECT * FROM submissions WHERE persona_id = ? AND idempotency_key = ?").bind(ctx.persona, args.idempotency_key);
      const draft = await select.first();
      if (!draft) fail("not_prepared", "no prepared submission for this idempotency_key; call prepare_submission first");
      if (draft.confirmation_code !== args.confirmation_code) fail("invalid_confirmation_code", "confirmation_code does not match the prepared submission");
      if (!ctx.config.procedures.includes(draft.procedure_id)) fail("unknown_procedure", "this procedure is no longer offered by this service");
      if (draft.status === "submitted") return { receipt: receiptView(ctx, draft), replayed: true };

      const p = PROCEDURES[draft.procedure_id];
      const selections = JSON.parse(draft.selections);
      const revoked = "the consent this submission was prepared under is no longer active; grant consent and prepare again";
      const consent = await ctx.db
        .prepare("SELECT * FROM consents WHERE persona_id = ? AND consent_id = ? AND procedure_id = ? AND revoked_at IS NULL")
        .bind(ctx.persona, draft.consent_id, draft.procedure_id)
        .first();
      if (!consent) fail("consent_revoked", revoked);
      // Decided from the consent and the declaration before anything is written; the batch below
      // still applies only while that same consent is active.
      const records = derivedFields(ctx, draft.procedure_id, selections, usableScopes(ctx, draft.procedure_id, consent));
      const receipt = randomId(`GX-${p.receipt_prefix}-`, 12);
      const now = new Date().toISOString();
      const won = "EXISTS (SELECT 1 FROM submissions WHERE persona_id = ? AND idempotency_key = ? AND receipt_number = ?)";
      // One atomic batch. Only one concurrent caller can move the row out of 'prepared', and only
      // while the consent it was prepared under is still active; the rest of the batch applies
      // solely for the receipt number that won.
      await ctx.db.batch([
        ctx.db
          .prepare(
            "UPDATE submissions SET status = 'submitted', receipt_number = ?, result = ?, submitted_at = ? " +
              "WHERE persona_id = ? AND idempotency_key = ? AND status = 'prepared' AND confirmation_code = ? " +
              "AND EXISTS (SELECT 1 FROM consents c WHERE c.consent_id = submissions.consent_id " +
              "AND c.persona_id = submissions.persona_id AND c.procedure_id = submissions.procedure_id AND c.revoked_at IS NULL)",
          )
          .bind(receipt, JSON.stringify(officeResult(draft.procedure_id, selections)), now, ctx.persona, args.idempotency_key, args.confirmation_code),
        ...records.map((f) =>
          ctx.db
            .prepare(
              "INSERT INTO resident_fields (persona_id, field, scope, value, source_receipt, updated_at) " +
                `SELECT ?, ?, ?, ?, ?, ? WHERE ${won} ` +
                "ON CONFLICT (persona_id, field) DO UPDATE SET scope = excluded.scope, value = excluded.value, " +
                "source_receipt = excluded.source_receipt, updated_at = excluded.updated_at",
            )
            .bind(ctx.persona, f.field, FIELD_SCOPE[f.field], JSON.stringify(f.value), receipt, now, ctx.persona, args.idempotency_key, receipt),
        ),
        ctx.db
          .prepare(AUDIT_SQL + won)
          .bind(ctx.persona, "application_submitted", "submit_application", draft.procedure_id, p.purpose, receipt, 1, now, ctx.persona, args.idempotency_key, receipt),
      ]);
      const row = await select.first();
      if (!row || row.status !== "submitted") {
        fail("consent_revoked", revoked);
      }
      return { receipt: receiptView(ctx, row), replayed: row.receipt_number !== receipt };
    },
  },

  get_receipt: {
    description: "Look up one of the resident's own receipts and the simulated counter's result.",
    readOnly: true,
    properties: { receipt_number: { type: "string" } },
    async run(ctx, raw) {
      const args = checkArgs(raw, this.properties);
      if (typeof args.receipt_number !== "string" || !/^GX-[A-Z]{2}-[0-9A-Z]{12}$/.test(args.receipt_number)) fail("invalid_arguments", "receipt_number is malformed");
      const row = await ctx.db
        .prepare("SELECT * FROM submissions WHERE persona_id = ? AND receipt_number = ? AND status = 'submitted'")
        .bind(ctx.persona, args.receipt_number)
        .first();
      if (!row) fail("not_found", "no such receipt for this resident");
      return { receipt: receiptView(ctx, row) };
    },
  },

  list_receipts: {
    description: "List the resident's own receipts, newest first.",
    readOnly: true,
    properties: {},
    async run(ctx, raw) {
      checkArgs(raw, {});
      const rows = await ctx.db
        .prepare("SELECT * FROM submissions WHERE persona_id = ? AND status = 'submitted' ORDER BY submitted_at DESC, receipt_number LIMIT 50")
        .bind(ctx.persona)
        .all();
      return { receipts: rows.results.map((row) => receiptView(ctx, row)) };
    },
  },

  reset_demo: {
    description:
      "Clear this resident's synthetic demo state (consents, drafts, receipts, stored fields) so procedures can be filed again. Demo only; requires resident_confirmed: true.",
    idempotent: true,
    properties: { resident_confirmed: { type: "boolean" } },
    async run(ctx, raw) {
      const args = checkArgs(raw, this.properties);
      requireConfirmed(args.resident_confirmed);
      return resetResidentPayload(ctx);
    },
  },
};

function toolList(config) {
  return Object.entries(TOOLS).map(([name, tool]) => {
    const properties = structuredClone(tool.properties);
    if (properties.procedure_id) properties.procedure_id.enum = config.procedures;
    if (properties.scopes) {
      const used = config.procedures.flatMap((id) => config.workflows[id].reuse);
      properties.scopes.items.enum = Object.keys(SCOPES).filter((s) => used.includes(s));
    }
    return {
      name,
      description: tool.description,
      inputSchema: { type: "object", properties, required: Object.keys(properties), additionalProperties: false },
      annotations: {
        readOnlyHint: Boolean(tool.readOnly),
        destructiveHint: name === "reset_demo",
        idempotentHint: Boolean(tool.readOnly || tool.idempotent),
        openWorldHint: false,
      },
    };
  });
}

function toolReply(payload, isError) {
  return { content: [{ type: "text", text: JSON.stringify(payload) }], structuredContent: payload, isError };
}

// ---------------------------------------------------------------------------------------------
// MCP (Streamable HTTP, stateless: every POST is self-contained, replies are plain JSON)

async function handleRpc(message, ctx) {
  if (message === null || typeof message !== "object" || Array.isArray(message) || message.jsonrpc !== "2.0") {
    return rpcError(null, -32600, "expected a single JSON-RPC 2.0 message (batches are not supported)", 400);
  }
  const hasId = Object.hasOwn(message, "id");
  if (hasId && typeof message.id !== "string" && !Number.isFinite(message.id)) {
    return rpcError(null, -32600, "id must be a string or a number", 400);
  }
  if (typeof message.method !== "string") {
    // A response to a server request: this server never sends any, so there is nothing to match.
    return hasId && (Object.hasOwn(message, "result") || Object.hasOwn(message, "error"))
      ? json(202, null)
      : rpcError(hasId ? message.id : null, -32600, "method is required", 400);
  }
  if (!hasId) return json(202, null); // notifications/initialized and friends
  const { id, method } = message;
  const params = message.params === undefined ? {} : message.params;
  if (params === null || typeof params !== "object" || Array.isArray(params)) return rpcError(id, -32602, "params must be an object");

  if (method === "initialize") {
    const wanted = params.protocolVersion;
    return rpcResult(id, {
      protocolVersion: PROTOCOL_VERSIONS.includes(wanted) ? wanted : PROTOCOL_VERSIONS[0],
      capabilities: { tools: { listChanged: false } },
      serverInfo: { name: SERVER_NAME, title: "Government X demo counter (synthetic)", version: ctx.sha },
      instructions:
        `${NOTICE} Flow: list_procedures, grant_consent (after the resident agrees to the purpose and scopes), ` +
        "prepare_submission, show the preview to the resident, submit_application with resident_confirmed: true, then get_receipt. " +
        "get_reusable_fields returns stored fields only while a consent is active.",
    });
  }
  if (method === "ping") return rpcResult(id, {});
  if (method === "tools/list") return rpcResult(id, { tools: toolList(ctx.config) });
  if (method === "tools/call") {
    const tool = typeof params.name === "string" && Object.hasOwn(TOOLS, params.name) ? TOOLS[params.name] : null;
    if (!tool) return rpcError(id, -32602, "unknown tool");
    try {
      return rpcResult(id, toolReply(await tool.run(ctx, params.arguments), false));
    } catch (err) {
      if (err instanceof ToolError) {
        return rpcResult(id, toolReply({ error: { code: err.code, message: err.message, ...(err.data ? { data: err.data } : {}) } }, true));
      }
      console.error("gov_api tool failure:", params.name, err instanceof Error ? err.name : "error");
      return rpcError(id, -32603, "internal error");
    }
  }
  return rpcError(id, -32601, "method not found");
}

async function readBody(request) {
  const declared = Number(request.headers.get("content-length") || "0");
  if (declared > MAX_BODY_BYTES) return null;
  const chunks = [];
  let size = 0;
  if (request.body) {
    const reader = request.body.getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > MAX_BODY_BYTES) {
        await reader.cancel();
        return null;
      }
      chunks.push(value);
    }
  }
  const all = new Uint8Array(size);
  let at = 0;
  for (const c of chunks) {
    all.set(c, at);
    at += c.byteLength;
  }
  return new TextDecoder("utf-8", { fatal: false }).decode(all);
}

async function handleMcp(request, env) {
  const config = parseServiceConfig(env.SERVICE_CONFIG);
  const sha = releaseSha(env);
  if (!config || !sha || !tokensConfigured(env) || !env.DB) {
    return json(503, { error: "service_not_configured", detail: "see GET /health" });
  }
  // Browsers attach Origin; only this service's own origin may call it (DNS rebinding and
  // cross-site requests are refused). Clients that are not browsers send no Origin.
  const origin = request.headers.get("origin");
  if (origin !== null && origin !== new URL(request.url).origin) return json(403, { error: "origin_not_allowed" });
  if (request.method !== "POST") return json(405, { error: "method_not_allowed" }, { allow: "POST" });
  const slot = await authenticate(request, env);
  if (!slot) return json(401, { error: "unauthorized" }, { "www-authenticate": 'Bearer realm="gov-demo"' });
  if (!/^application\/json\b/i.test(request.headers.get("content-type") || "")) return json(415, { error: "unsupported_media_type" });
  const version = request.headers.get("mcp-protocol-version");
  if (version !== null && !PROTOCOL_VERSIONS.includes(version)) return json(400, { error: "unsupported_protocol_version", supported: PROTOCOL_VERSIONS });
  const text = await readBody(request);
  if (text === null) return json(413, { error: "payload_too_large" });
  let message;
  try {
    message = JSON.parse(text);
  } catch {
    return rpcError(null, -32700, "parse error", 400);
  }
  return handleRpc(message, { db: env.DB, config, sha, slot, persona: await personaId(slot) });
}

async function latestConsentRows(db, persona) {
  const rows = await db
    .prepare("SELECT * FROM consents WHERE persona_id = ? ORDER BY granted_at DESC, consent_id")
    .bind(persona)
    .all();
  const latest = new Map();
  for (const row of rows.results) {
    if (!latest.has(row.procedure_id)) latest.set(row.procedure_id, row);
  }
  return latest;
}

async function latestSubmissionRows(db, persona) {
  const rows = await db
    .prepare(
      "SELECT * FROM submissions WHERE persona_id = ? ORDER BY COALESCE(submitted_at, prepared_at) DESC, idempotency_key",
    )
    .bind(persona)
    .all();
  const latest = new Map();
  for (const row of rows.results) {
    if (!latest.has(row.procedure_id)) latest.set(row.procedure_id, row);
  }
  return latest;
}

function procedurePhase(consentRow, submissionRow) {
  if (submissionRow?.status === "submitted") {
    return { phase: "submitted", receipt_number: submissionRow.receipt_number, label: "Submitted" };
  }
  if (submissionRow?.status === "prepared") {
    return { phase: "in_progress", receipt_number: null, label: "Procedure started — in progress" };
  }
  if (consentRow && !consentRow.revoked_at) {
    return { phase: "consent_only", receipt_number: null, label: "Consent granted — ready to file" };
  }
  return { phase: "available", receipt_number: null, label: "Not started" };
}

async function resetResidentDemo(ctx) {
  const p = ctx.persona;
  await ctx.db.batch([
    ctx.db.prepare("DELETE FROM audit_events WHERE persona_id = ?").bind(p),
    ctx.db.prepare("DELETE FROM resident_fields WHERE persona_id = ?").bind(p),
    ctx.db.prepare("DELETE FROM submissions WHERE persona_id = ?").bind(p),
    ctx.db.prepare("DELETE FROM consents WHERE persona_id = ?").bind(p),
  ]);
}

async function resetResidentPayload(ctx) {
  await resetResidentDemo(ctx);
  const status = await buildResidentStatus(ctx);
  return { reset: true, ...status };
}

async function buildResidentStatus(ctx) {
  const portal = RESIDENT_PORTAL[ctx.slot];
  const consents = await latestConsentRows(ctx.db, ctx.persona);
  const submissions = await latestSubmissionRows(ctx.db, ctx.persona);
  const procedures = ctx.config.procedures.map((id) => {
    const consentRow = consents.get(id) || null;
    const submissionRow = submissions.get(id) || null;
    const phase = procedurePhase(consentRow, submissionRow);
    const consent_status =
      consentRow === null ? "none" : consentRow.revoked_at ? "revoked" : "active";
    return {
      procedure_id: id,
      title: titleOf(ctx.config, id),
      description: PROCEDURES[id].description,
      consent_status,
      submission_status: submissionRow ? submissionRow.status : "none",
      receipt_number: phase.receipt_number,
      status_label: phase.label,
      phase: phase.phase,
    };
  });
  return {
    synthetic_only: true,
    notice: NOTICE,
    resident: {
      signed_in: true,
      display_name: portal.full_name,
      sign_in_method: portal.sign_in,
    },
    procedures,
    mcp: { path: "/mcp", transport: "streamable-http", auth: "Bearer <your resident token>" },
    polled_at: new Date().toISOString(),
  };
}

async function handleResidentStatus(request, env, config, sha) {
  if (request.method === "OPTIONS") {
    return json(204, null, {
      allow: "GET, OPTIONS",
      "access-control-allow-methods": "GET, OPTIONS",
      "access-control-allow-headers": "authorization, content-type",
      "access-control-max-age": "86400",
    });
  }
  if (request.method !== "GET") return json(405, { error: "method_not_allowed" }, { allow: "GET" });
  const slot = await authenticate(request, env);
  if (!slot) return json(401, { error: "unauthorized" }, { "www-authenticate": 'Bearer realm="gov-demo"' });
  const persona = await personaId(slot);
  const payload = await buildResidentStatus({ db: env.DB, config, sha, slot, persona });
  const origin = request.headers.get("origin");
  const cors = origin ? { "access-control-allow-origin": origin, vary: "Origin" } : {};
  const url = new URL(request.url);
  if (url.pathname === "/resident/status.js") {
    const cb = url.searchParams.get("callback");
    if (typeof cb !== "string" || !/^[$A-Z_][0-9A-Z_$]*$/i.test(cb) || cb.length > 64) {
      return json(400, { error: "invalid_callback" });
    }
    const body = `${cb}(${JSON.stringify(payload)});`;
    return new Response(body, {
      status: 200,
      headers: {
        "content-type": "application/javascript; charset=utf-8",
        "cache-control": "no-store",
        "x-content-type-options": "nosniff",
        ...cors,
      },
    });
  }
  return json(200, payload, cors);
}

async function handleResidentReset(request, env, config, sha) {
  if (request.method === "OPTIONS") {
    return json(204, null, {
      allow: "POST, OPTIONS",
      "access-control-allow-methods": "POST, OPTIONS",
      "access-control-allow-headers": "authorization, content-type",
      "access-control-max-age": "86400",
    });
  }
  if (request.method !== "POST") return json(405, { error: "method_not_allowed" }, { allow: "POST" });
  const slot = await authenticate(request, env);
  if (!slot) return json(401, { error: "unauthorized" }, { "www-authenticate": 'Bearer realm="gov-demo"' });
  const persona = await personaId(slot);
  const payload = await resetResidentPayload({ db: env.DB, config, sha, slot, persona });
  const origin = request.headers.get("origin");
  const cors = origin ? { "access-control-allow-origin": origin, vary: "Origin" } : {};
  return json(200, payload, cors);
}

async function handleHealth(env) {
  const config = parseServiceConfig(env.SERVICE_CONFIG);
  const sha = releaseSha(env);
  const schema = await schemaVersion(env);
  const checks = {
    release_sha: sha !== null,
    service_config: config !== null,
    agent_tokens: tokensConfigured(env),
    database: schema === SCHEMA_VERSION,
  };
  const ok = Object.values(checks).every(Boolean);
  return json(ok ? 200 : 503, {
    ok,
    service: SERVER_NAME,
    sha,
    contract_version: config ? config.version : null,
    procedures: config ? config.procedures : null,
    schema_version: schema,
    expected_schema_version: SCHEMA_VERSION,
    mcp: { endpoint: "/mcp", transport: "streamable-http", stateless: true, protocol_versions: PROTOCOL_VERSIONS, auth: "bearer" },
    synthetic_only: true,
    checks,
  });
}

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    try {
      if (pathname === "/health") {
        if (request.method !== "GET") return json(405, { error: "method_not_allowed" }, { allow: "GET" });
        return await handleHealth(env);
      }
      if (pathname === "/resident/status" || pathname === "/resident/status.js") {
        const config = parseServiceConfig(env.SERVICE_CONFIG);
        const sha = releaseSha(env);
        if (!config || !sha || !tokensConfigured(env)) {
          return json(503, { error: "service_not_configured", detail: "see GET /health" });
        }
        const schema = await schemaVersion(env);
        if (schema !== SCHEMA_VERSION) return json(503, { error: "service_not_configured", detail: "database not migrated" });
        return await handleResidentStatus(request, env, config, sha);
      }
      if (pathname === "/resident/reset") {
        const config = parseServiceConfig(env.SERVICE_CONFIG);
        const sha = releaseSha(env);
        if (!config || !sha || !tokensConfigured(env)) {
          return json(503, { error: "service_not_configured", detail: "see GET /health" });
        }
        const schema = await schemaVersion(env);
        if (schema !== SCHEMA_VERSION) return json(503, { error: "service_not_configured", detail: "database not migrated" });
        return await handleResidentReset(request, env, config, sha);
      }
      if (pathname === "/mcp") return await handleMcp(request, env);
      return json(404, { error: "not_found" });
    } catch (err) {
      console.error("gov_api request failure:", err instanceof Error ? err.name : "error");
      return json(500, { error: "internal_error" });
    }
  },
};
