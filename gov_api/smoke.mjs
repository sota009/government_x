#!/usr/bin/env node
// Portable MCP client and repeatable smoke test for gov_api/worker.mjs. Node 20+, no packages.
//
//   GOV_API_URL=https://<worker host> RELEASE_SHA=<40 hex> \
//   GOV_DEMO_AGENT_TOKEN_A=... GOV_DEMO_AGENT_TOKEN_B=... \
//   [SERVICE_CONFIG="$(cat app/service.json)"] node gov_api/smoke.mjs
//
// Exit 0 and a final `SMOKE_RESULT {"ok":true,...}` line on success; exit 1 otherwise.
//
// Safe to run against dev and production, and to repeat. The two demo residents (the tokens
// themselves) are only read: authentication, tools/list, list_procedures. Everything that writes
// runs as two separate smoke-test residents whose bearers are derived from the tokens
// (smokeToken below; the Worker derives the same values), so no consent, receipt or stored field
// of a demo resident is created, changed or revoked. Per offered procedure the smoke residents
// get: consents (granted, then revoked), one submission keyed by RELEASE_SHA (a rerun returns
// the same receipt), the fields that submission records, and audit rows.
// With SERVICE_CONFIG (the deployed app/service.json, version 1 or 2) the run also proves that the
// service behaves as that declaration says: titles, the scopes a consent can cover and reuse can
// return, and the fields an accepted submission stores - and does not store.
// Tokens are read from the environment only, are sent to the GOV_API_URL origin only (redirects
// are refused) and are never printed.
import { pathToFileURL } from "node:url";

const PROTOCOL_VERSION = "2025-06-18";
const KNOWN_SCOPES = ["identity", "address", "household", "contact"];
const EXPECTED_TOOLS = [
  "get_consent_status", "get_receipt", "get_reusable_fields", "grant_consent", "list_procedures",
  "list_receipts", "prepare_submission", "reset_demo", "revoke_consent", "submit_application",
];

// Bearer of the smoke-test resident paired with a demo token (same derivation as worker.mjs).
export async function smokeToken(token) {
  const bytes = (text) => new TextEncoder().encode(text);
  const key = await crypto.subtle.importKey("raw", bytes(token), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = new Uint8Array(await crypto.subtle.sign("HMAC", key, bytes("government-x-gov-api/smoke-token/v1")));
  return "smoke_" + [...mac].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export function serviceOrigin(raw) {
  let url;
  try {
    url = new URL(raw);
  } catch {
    throw new Error("GOV_API_URL is not a URL");
  }
  const loopback = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
  if (url.protocol !== "https:" && !(url.protocol === "http:" && loopback)) throw new Error("GOV_API_URL must be https");
  if (url.username || url.password || url.search || url.hash || !["", "/"].includes(url.pathname)) {
    throw new Error("GOV_API_URL must be the bare service origin");
  }
  return url.origin;
}

// Minimal MCP Streamable HTTP client: one POST per message, JSON replies, bearer credential.
export class McpClient {
  constructor(origin, token) {
    this.origin = serviceOrigin(origin);
    this.token = token;
    this.nextId = 1;
    this.protocolVersion = null;
  }

  async post(message) {
    const headers = { "content-type": "application/json", accept: "application/json, text/event-stream" };
    if (this.token) headers.authorization = `Bearer ${this.token}`;
    if (this.protocolVersion) headers["mcp-protocol-version"] = this.protocolVersion;
    return fetch(`${this.origin}/mcp`, {
      method: "POST",
      headers,
      body: JSON.stringify(message),
      redirect: "error",
      signal: AbortSignal.timeout(20000),
    });
  }

  async request(method, params = {}) {
    const id = this.nextId++;
    const response = await this.post({ jsonrpc: "2.0", id, method, params });
    if (response.status !== 200) throw new Error(`${method}: HTTP ${response.status}`);
    const reply = await response.json();
    if (reply.jsonrpc !== "2.0" || reply.id !== id) throw new Error(`${method}: reply does not match the request`);
    if (reply.error) throw new Error(`${method}: JSON-RPC error ${reply.error.code}`);
    return reply.result;
  }

  async connect() {
    const result = await this.request("initialize", {
      protocolVersion: PROTOCOL_VERSION,
      capabilities: {},
      clientInfo: { name: "gov-api-smoke", version: "1" },
    });
    this.protocolVersion = result.protocolVersion;
    const ack = await this.post({ jsonrpc: "2.0", method: "notifications/initialized" });
    if (ack.status !== 202) throw new Error(`notifications/initialized: HTTP ${ack.status}`);
    return result;
  }

  // Returns {ok: true, data} or {ok: false, code, data} for a tool-level refusal.
  async call(name, args = {}) {
    const result = await this.request("tools/call", { name, arguments: args });
    const data = JSON.parse(result.content[0].text);
    return result.isError ? { ok: false, code: data.error.code, data: data.error.data } : { ok: true, data };
  }
}

function check(condition, what) {
  if (!condition) throw new Error(what);
}

function sameSet(x, y) {
  return JSON.stringify([...new Set(x)].sort()) === JSON.stringify([...new Set(y)].sort());
}

async function refused(promise, code, what) {
  const reply = await promise;
  check(!reply.ok && reply.code === code, `${what}: expected ${code}, got ${reply.ok ? "success" : reply.code}`);
}

async function accepted(promise, what) {
  const reply = await promise;
  check(reply.ok, `${what}: refused with ${reply.code}`);
  return reply.data;
}

export async function runSmoke({ url, sha, tokenA, tokenB, serviceConfig, log = () => {} }) {
  const origin = serviceOrigin(url);
  check(/^[0-9a-f]{40}$/.test(sha || ""), "RELEASE_SHA must be a 40-character commit SHA");
  check(tokenA && tokenB && tokenA !== tokenB, "GOV_DEMO_AGENT_TOKEN_A and _B must both be set and differ");
  const declared = serviceConfig ? JSON.parse(serviceConfig) : null;
  const expected = declared ? declared.procedures : null;
  let steps = 0;
  const step = async (name, fn) => {
    try {
      const value = await fn();
      steps += 1;
      log(`smoke ok: ${name}`);
      return value;
    } catch (err) {
      throw new Error(`${name}: ${err.message}`);
    }
  };

  const health = await step("health reports this release", async () => {
    const response = await fetch(`${origin}/health`, { redirect: "error", signal: AbortSignal.timeout(20000) });
    const text = await response.text();
    check(!text.includes(tokenA) && !text.includes(tokenB), "health must not contain credentials");
    const body = JSON.parse(text);
    check(response.status === 200 && body.ok === true, `unhealthy (HTTP ${response.status}): ${JSON.stringify(body.checks)}`);
    check(body.sha === sha, "deployed sha differs from RELEASE_SHA");
    check(Array.isArray(body.procedures) && body.procedures.length > 0, "no procedures declared");
    if (expected) check(JSON.stringify(body.procedures) === JSON.stringify(expected), "procedures differ from SERVICE_CONFIG");
    if (declared) check(body.contract_version === declared.version, "contract version differs from SERVICE_CONFIG");
    return body;
  });

  await step("requests without a valid token are rejected", async () => {
    for (const token of [null, "not-a-configured-token-".padEnd(48, "x")]) {
      const response = await new McpClient(origin, token).post({ jsonrpc: "2.0", id: 1, method: "tools/list" });
      check(response.status === 401, `expected 401, got ${response.status}`);
    }
  });

  const demo = [new McpClient(origin, tokenA), new McpClient(origin, tokenB)];
  await step("demo tokens: initialize, initialized, tools/list (read only)", async () => {
    for (const client of demo) {
      const init = await client.connect();
      check(init.protocolVersion === PROTOCOL_VERSION, "protocol version was not accepted");
      check(init.serverInfo.version === sha, "serverInfo.version differs from RELEASE_SHA");
      const names = (await client.request("tools/list")).tools.map((t) => t.name).sort();
      check(JSON.stringify(names) === JSON.stringify(EXPECTED_TOOLS), `unexpected tools: ${names.join(",")}`);
      const list = (await accepted(client.call("list_procedures"), "list_procedures")).procedures;
      check(JSON.stringify(list.map((p) => p.procedure_id)) === JSON.stringify(health.procedures), "procedures differ from /health");
    }
  });

  // From here on only the smoke-test residents act.
  const smokeA = await smokeToken(tokenA);
  const a = new McpClient(origin, smokeA);
  const b = new McpClient(origin, await smokeToken(tokenB));
  await step("smoke residents connect", async () => {
    await a.connect();
    await b.connect();
  });

  const procedures = await step("list_procedures matches the declaration", async () => {
    const list = (await accepted(a.call("list_procedures"), "list_procedures")).procedures;
    check(JSON.stringify(list.map((p) => p.procedure_id)) === JSON.stringify(health.procedures), "procedures differ from /health");
    for (const proc of list) {
      const id = proc.procedure_id;
      const offered = [...proc.consent.required_scopes, ...proc.consent.optional_scopes];
      check(Array.isArray(proc.records), `${id}: the catalog does not say what a submission records`);
      check(sameSet(Object.keys(proc.consent.scope_fields), offered), `${id}: scope_fields differ from the offered scopes`);
      const reusable = offered.flatMap((scope) => proc.consent.scope_fields[scope]);
      check(proc.records.every((field) => reusable.includes(field)), `${id}: records a field outside the offered scopes`);
      const workflow = declared && declared.workflows ? declared.workflows[id] : null;
      if (!workflow) continue;
      check(proc.title === workflow.title, `${id}: title differs from SERVICE_CONFIG`);
      check(sameSet(offered, workflow.reuse), `${id}: offered scopes differ from reuse in SERVICE_CONFIG`);
      check(sameSet(proc.records, workflow.persist), `${id}: recorded fields differ from persist in SERVICE_CONFIG`);
    }
    return list;
  });

  const recorded = new Set();
  for (const proc of procedures) {
    const id = proc.procedure_id;
    const key = `smoke-${sha.slice(0, 12)}-${id}`;
    // Consent to everything the workflow offers, so reuse is checked against the whole declaration.
    const offered = [...proc.consent.required_scopes, ...proc.consent.optional_scopes];
    const grant = { procedure_id: id, purpose: proc.consent.purpose, scopes: offered };
    let filedNow = false;
    const selections = Object.fromEntries(Object.entries(proc.selections).map(([k, sel]) => [k, sel.options[0].id]));

    const consent = await step(`${id}: consent needs purpose, scopes and confirmation`, async () => {
      await refused(a.call("grant_consent", { ...grant, resident_confirmed: false }), "confirmation_required", "unconfirmed grant");
      await refused(a.call("grant_consent", { ...grant, purpose: "other-purpose", resident_confirmed: true }), "purpose_mismatch", "wrong purpose");
      for (const scope of KNOWN_SCOPES.filter((s) => !offered.includes(s))) {
        await refused(a.call("grant_consent", { ...grant, scopes: [...offered, scope], resident_confirmed: true }), "invalid_scope", `scope ${scope} outside the workflow`);
      }
      let reply = await a.call("grant_consent", { ...grant, resident_confirmed: true });
      if (!reply.ok && reply.code === "consent_conflict") {
        // Left over from interactive use with different scopes: replace it.
        await accepted(a.call("revoke_consent", { consent_id: reply.data.consent_id, resident_confirmed: true }), "revoke leftover consent");
        reply = await a.call("grant_consent", { ...grant, resident_confirmed: true });
      }
      check(reply.ok && reply.data.consent.status === "active", `grant refused: ${reply.code}`);
      return reply.data.consent;
    });

    await step(`${id}: earlier receipts are reusable under this consent`, async () => {
      const fields = (await accepted(a.call("get_reusable_fields", { procedure_id: id }), "get_reusable_fields")).fields;
      check(fields.length > 0 && fields.every((f) => consent.scopes.includes(f.scope)), "fields outside the consented scopes");
      check(sameSet(consent.scopes, offered), "consent does not cover exactly the offered scopes");
      check(sameSet(fields.map((f) => f.field), offered.flatMap((scope) => proc.consent.scope_fields[scope])), "reusable fields differ from the workflow's scopes");
      for (const f of fields) if (recorded.has(f.field)) check(f.source === "receipt", `${f.field} was not reused from its receipt`);
    });

    const receipt = await step(`${id}: confirm before write, idempotent submission`, async () => {
      const draft = await accepted(a.call("prepare_submission", { procedure_id: id, selections, idempotency_key: key }), "prepare_submission");
      if (draft.status === "prepared") {
        check(draft.preview.title === proc.title, "preview title differs from the catalog");
        check(sameSet(draft.preview.will_record.map((f) => f.field), proc.records), "preview would record other fields than the workflow persists");
        check(sameSet(draft.preview.fields_to_send.map((f) => f.scope), offered), "preview would send other scopes than consented");
      }
      const send = { idempotency_key: key, confirmation_code: draft.confirmation_code };
      await refused(a.call("submit_application", { ...send, resident_confirmed: false }), "confirmation_required", "unconfirmed submit");
      const sent = await accepted(a.call("submit_application", { ...send, resident_confirmed: true }), "submit_application");
      filedNow = sent.replayed === false;
      const first = sent.receipt;
      check(first.title === proc.title, "receipt title differs from the catalog");
      const again = (await accepted(a.call("submit_application", { ...send, resident_confirmed: true }), "repeat submit")).receipt;
      check(first.receipt_number === again.receipt_number, "repeat submission produced a different receipt");
      check(first.result.status === "accepted" && first.result.simulated === true, "unexpected counter result");
      const other = { ...selections };
      const [firstKey, firstSel] = Object.entries(proc.selections)[0];
      other[firstKey] = firstSel.options[1].id;
      await refused(a.call("prepare_submission", { procedure_id: id, selections: other, idempotency_key: key }), "idempotency_conflict", "key reuse");
      await refused(b.call("submit_application", { ...send, resident_confirmed: true }), "not_prepared", "other resident replay");
      return first;
    });

    await step(`${id}: receipt and stored fields on a new connection`, async () => {
      const fresh = new McpClient(origin, smokeA);
      await fresh.connect();
      const seen = (await accepted(fresh.call("get_receipt", { receipt_number: receipt.receipt_number }), "get_receipt")).receipt;
      check(seen.receipt_number === receipt.receipt_number && seen.procedure_id === id, "receipt differs on a new connection");
      const listed = (await accepted(fresh.call("list_receipts"), "list_receipts")).receipts;
      check(listed.some((r) => r.receipt_number === receipt.receipt_number), "receipt missing from list_receipts");
      const fields = (await accepted(fresh.call("get_reusable_fields", { procedure_id: id }), "get_reusable_fields")).fields;
      for (const f of fields) if (f.source === "receipt") recorded.add(f.field);
      // What this receipt stored is what the workflow persists: nothing else, and (unless an
      // earlier run already filed it and a later receipt has since replaced a value) all of it.
      const stored = fields.filter((f) => f.source_receipt === receipt.receipt_number).map((f) => f.field);
      check(stored.every((field) => proc.records.includes(field)), "the receipt stored a field the workflow does not persist");
      if (filedNow) check(sameSet(stored, proc.records), "the receipt did not store exactly the fields the workflow persists");
    });

    await step(`${id}: the other resident cannot see it`, async () => {
      await refused(b.call("get_receipt", { receipt_number: receipt.receipt_number }), "not_found", "other resident get_receipt");
      const listed = (await accepted(b.call("list_receipts"), "list_receipts")).receipts;
      check(!listed.some((r) => r.receipt_number === receipt.receipt_number), "receipt visible to the other resident");
      const consents = (await accepted(b.call("get_consent_status"), "get_consent_status")).consents;
      check(!consents.some((c) => c.consent_id === consent.consent_id), "consent visible to the other resident");
      await refused(b.call("revoke_consent", { consent_id: consent.consent_id, resident_confirmed: true }), "not_found", "other resident revoke");
      await refused(demo[0].call("get_receipt", { receipt_number: receipt.receipt_number }), "not_found", "demo resident get_receipt");
    });

    await step(`${id}: revoking consent disables reuse`, async () => {
      await refused(a.call("revoke_consent", { consent_id: consent.consent_id, resident_confirmed: false }), "confirmation_required", "unconfirmed revoke");
      const revoked = (await accepted(a.call("revoke_consent", { consent_id: consent.consent_id, resident_confirmed: true }), "revoke_consent")).consent;
      check(revoked.status === "revoked", "consent still active");
      await refused(a.call("get_reusable_fields", { procedure_id: id }), "consent_required", "reuse after revoke");
      await refused(a.call("prepare_submission", { procedure_id: id, selections, idempotency_key: `${key}-revoked` }), "consent_required", "prepare after revoke");
      await accepted(a.call("get_receipt", { receipt_number: receipt.receipt_number }), "receipt after revoke");
    });
  }
  return { ok: true, sha, procedures: health.procedures, steps };
}

async function main() {
  const { GOV_API_URL, RELEASE_SHA, GOV_DEMO_AGENT_TOKEN_A, GOV_DEMO_AGENT_TOKEN_B, SERVICE_CONFIG } = process.env;
  const secrets = [];
  for (const token of [GOV_DEMO_AGENT_TOKEN_A, GOV_DEMO_AGENT_TOKEN_B]) if (token) secrets.push(token, await smokeToken(token));
  const scrub = (text) => {
    let out = String(text);
    for (const secret of secrets) out = out.split(secret).join("[redacted]");
    return out;
  };
  try {
    check(GOV_API_URL, "GOV_API_URL is not set");
    const result = await runSmoke({
      url: GOV_API_URL,
      sha: RELEASE_SHA,
      tokenA: GOV_DEMO_AGENT_TOKEN_A,
      tokenB: GOV_DEMO_AGENT_TOKEN_B,
      serviceConfig: SERVICE_CONFIG,
      log: (line) => console.log(scrub(line)),
    });
    console.log("SMOKE_RESULT " + JSON.stringify(result));
  } catch (err) {
    const cause = err && err.cause && err.cause.message ? ` (${err.cause.message})` : "";
    console.log("SMOKE_RESULT " + JSON.stringify({ ok: false, error: scrub(`${err && err.message}${cause}`) }));
    process.exitCode = 1;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) await main();
