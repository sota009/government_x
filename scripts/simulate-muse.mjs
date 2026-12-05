#!/usr/bin/env node
// Drive MCP tools like Muse would (resident A). Reads GOV_API_URL and GOV_DEMO_AGENT_TOKEN_A.
import { pathToFileURL } from "node:url";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const smokePath = path.join(root, "gov_api", "smoke.mjs");
const { McpClient, serviceOrigin } = await import(pathToFileURL(smokePath));

function loadEnv() {
  const env = { ...process.env };
  for (const file of [path.join(root, "gov_api", ".dev.vars"), path.join(root, ".dev.vars")]) {
    if (!fs.existsSync(file)) continue;
    for (const line of fs.readFileSync(file, "utf8").split("\n")) {
      const m = /^([A-Z0-9_]+)=(.*)$/.exec(line.trim());
      if (m) env[m[1]] = m[2].replace(/^["']|["']$/g, "");
    }
  }
  return env;
}

const env = loadEnv();
const origin = serviceOrigin(env.GOV_API_URL || "http://127.0.0.1:8787");
const token = env.GOV_DEMO_AGENT_TOKEN_A;
if (!token) {
  console.error("GOV_DEMO_AGENT_TOKEN_A is required");
  process.exit(2);
}

const client = new McpClient(origin, token);
await client.connect();
const key = "muse-demo-" + Date.now().toString(36).slice(0, 12);
const moveIn = { new_address: "addr-mihon-1", move_in_date: "2027-04-01" };

async function must(name, args) {
  const reply = await client.call(name, args);
  if (!reply.ok) throw new Error(`${name}: ${reply.code}`);
  return reply.data;
}

await must("grant_consent", {
  procedure_id: "move-in",
  purpose: "move-in-registration",
  scopes: ["identity", "address"],
  resident_confirmed: true,
});
const prepared = await must("prepare_submission", {
  procedure_id: "move-in",
  selections: moveIn,
  idempotency_key: key,
});
console.log("prepared", prepared.confirmation_code);
await new Promise((r) => setTimeout(r, 2500));
const submitted = await must("submit_application", {
  idempotency_key: key,
  confirmation_code: prepared.confirmation_code,
  resident_confirmed: true,
});
console.log("receipt", submitted.receipt.receipt_number);