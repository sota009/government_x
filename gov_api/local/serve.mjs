// Run gov_api/worker.mjs locally on Node 20+ against a real SQLite file. No npm packages,
// no Cloudflare account. For tests and local trials only; this file is never deployed.
//
//   SERVICE_CONFIG="$(cat app/service.json)" RELEASE_SHA=$(git rev-parse HEAD) \
//   GOV_DEMO_AGENT_TOKEN_A=... GOV_DEMO_AGENT_TOKEN_B=... \
//   node gov_api/local/serve.mjs --db /path/to/gov.sqlite [--port 8787] [--no-migrate]
//
// Prints one line `{"listening": <port>}` when ready. The Worker sees the same env names it
// gets on Cloudflare; a variable that is not set here stays undefined for the Worker.
import { spawn, spawnSync } from "node:child_process";
import http from "node:http";
import path from "node:path";
import readline from "node:readline";
import { fileURLToPath } from "node:url";

import worker from "../worker.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const python = process.env.PYTHON || "python3";
const bridgeScript = path.join(here, "d1_sqlite.py");

function option(name, fallback) {
  const at = process.argv.indexOf(name);
  return at === -1 ? fallback : process.argv[at + 1];
}

const dbFile = option("--db");
if (!dbFile) {
  console.error("usage: node gov_api/local/serve.mjs --db FILE [--port N] [--no-migrate]");
  process.exit(2);
}
if (!process.argv.includes("--no-migrate")) {
  const done = spawnSync(python, [bridgeScript, "migrate", dbFile, path.join(here, "..", "migrations")], { encoding: "utf8" });
  if (done.status !== 0) {
    console.error(done.stderr);
    process.exit(1);
  }
}

// The subset of the D1 client API that worker.mjs uses, with D1's shapes and its
// all-or-nothing batch(), executed by SQLite in a child process.
class Bridge {
  constructor() {
    this.pending = new Map();
    this.nextId = 1;
    this.child = spawn(python, [bridgeScript, "serve", dbFile], { stdio: ["pipe", "pipe", "inherit"] });
    readline.createInterface({ input: this.child.stdout }).on("line", (line) => {
      const reply = JSON.parse(line);
      const waiter = this.pending.get(reply.id);
      this.pending.delete(reply.id);
      if (!waiter) return;
      if (reply.error) waiter.reject(new Error(reply.error));
      else waiter.resolve(reply.results);
    });
    this.child.on("exit", () => {
      for (const waiter of this.pending.values()) waiter.reject(new Error("D1_ERROR: database process exited"));
    });
  }

  call(statements, batch) {
    return new Promise((resolve, reject) => {
      const id = this.nextId++;
      this.pending.set(id, { resolve, reject });
      this.child.stdin.write(JSON.stringify({ id, statements, batch }) + "\n");
    });
  }
}

class Statement {
  constructor(bridge, sql, params = []) {
    this.bridge = bridge;
    this.sql = sql;
    this.params = params;
  }

  bind(...values) {
    for (const v of values) {
      if (v === undefined || (typeof v === "object" && v !== null)) {
        throw new Error(`D1_TYPE_ERROR: Type '${v === undefined ? "undefined" : "object"}' not supported for value '${v}'`);
      }
    }
    return new Statement(this.bridge, this.sql, values.map((v) => (typeof v === "boolean" ? Number(v) : v)));
  }

  async all() {
    return (await this.bridge.call([{ sql: this.sql, params: this.params }], false))[0];
  }

  async run() {
    return this.all();
  }

  async first(column) {
    const row = (await this.all()).results[0] ?? null;
    return row === null || column === undefined ? row : row[column];
  }
}

class Database {
  constructor() {
    this.bridge = new Bridge();
  }

  prepare(sql) {
    return new Statement(this.bridge, sql);
  }

  batch(statements) {
    return this.bridge.call(statements.map((s) => ({ sql: s.sql, params: s.params })), true);
  }
}

const env = { DB: new Database() };
for (const name of ["SERVICE_CONFIG", "RELEASE_SHA", "GOV_DEMO_AGENT_TOKEN_A", "GOV_DEMO_AGENT_TOKEN_B"]) {
  if (process.env[name] !== undefined) env[name] = process.env[name];
}

const server = http.createServer(async (req, res) => {
  try {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const headers = new Headers();
    for (const [key, value] of Object.entries(req.headers)) headers.set(key, Array.isArray(value) ? value.join(", ") : value);
    const hasBody = req.method !== "GET" && req.method !== "HEAD";
    const request = new Request(`http://${req.headers.host || "127.0.0.1"}${req.url}`, {
      method: req.method,
      headers,
      body: hasBody ? Buffer.concat(chunks) : undefined,
    });
    const response = await worker.fetch(request, env, {});
    res.writeHead(response.status, Object.fromEntries(response.headers));
    res.end(Buffer.from(await response.arrayBuffer()));
  } catch (err) {
    res.writeHead(500, { "content-type": "text/plain" });
    res.end(`local harness error: ${err && err.message}`);
  }
});

server.listen(Number(option("--port", "0")), "127.0.0.1", () => {
  console.log(JSON.stringify({ listening: server.address().port }));
});

for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => {
    env.DB.bridge.child.kill();
    server.close(() => process.exit(0));
    server.closeAllConnections();
  });
}
