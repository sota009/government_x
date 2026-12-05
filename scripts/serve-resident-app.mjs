#!/usr/bin/env node
// Serve app/ with live JSONP status proxy for local hackathon demos. Not deployed.
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const appDir = path.join(root, "app");
const serve = path.join(root, "gov_api", "local", "serve.mjs");

function loadDevVars() {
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

function sha() {
  try {
    return spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
  } catch {
    return "0123456789abcdef0123456789abcdef01234567";
  }
}

const env = loadDevVars();
const serviceConfig = fs.readFileSync(path.join(appDir, "service.json"), "utf8").trim();
const dbFile = path.join(root, ".tmp", "resident-demo.sqlite");
fs.mkdirSync(path.dirname(dbFile), { recursive: true });

const workerEnv = {
  ...env,
  SERVICE_CONFIG: serviceConfig,
  RELEASE_SHA: sha(),
};
if (!workerEnv.GOV_DEMO_AGENT_TOKEN_A || !workerEnv.GOV_DEMO_AGENT_TOKEN_B) {
  console.error("Set GOV_DEMO_AGENT_TOKEN_A and GOV_DEMO_AGENT_TOKEN_B in gov_api/.dev.vars or the environment.");
  process.exit(2);
}

const worker = spawn("node", [serve, "--db", dbFile], { env: workerEnv, stdio: ["ignore", "pipe", "inherit"] });
const workerReady = new Promise((resolve, reject) => {
  worker.stdout.once("data", (buf) => {
    try {
      resolve(`http://127.0.0.1:${JSON.parse(buf.toString()).listening}`);
    } catch (e) {
      reject(e);
    }
  });
  worker.on("exit", (code) => reject(new Error("gov_api worker exited " + code)));
});

const mime = { ".html": "text/html", ".css": "text/css", ".js": "application/javascript", ".json": "application/json" };

function injectHtml(text, apiOrigin, port) {
  return text
    .replace(/data-gov-live-src=""/, 'data-gov-live-src="/live/status.js"')
    .replace(/data-gov-live-reset=""/, 'data-gov-live-reset="/live/reset.js"')
    .replace(/data-gov-api-base=""/, `data-gov-api-base="${apiOrigin}"`);
}

const main = async () => {
  const apiOrigin = await workerReady;
  const token = workerEnv.GOV_DEMO_AGENT_TOKEN_A;
  const port = Number(process.env.RESIDENT_APP_PORT || "5199");
  const server = http.createServer(async (req, res) => {
    try {
      const url = new URL(req.url || "/", `http://127.0.0.1:${port}`);
      if (url.pathname === "/live/status.js") {
        const upstream = `${apiOrigin}/resident/status.js?callback=__govStatus&t=${Date.now()}`;
        const upstreamRes = await fetch(upstream, { headers: { authorization: `Bearer ${token}` }, redirect: "error" });
        const body = await upstreamRes.text();
        res.writeHead(upstreamRes.status, { "content-type": "application/javascript; charset=utf-8", "cache-control": "no-store" });
        res.end(body);
        return;
      }
      if (url.pathname === "/live/reset.js") {
        const cb = /^[$A-Z_][0-9A-Z_$]*$/i.test(url.searchParams.get("callback") || "")
          ? url.searchParams.get("callback")
          : "__govReset";
        const resetRes = await fetch(`${apiOrigin}/resident/reset`, {
          method: "POST",
          headers: { authorization: `Bearer ${token}` },
          redirect: "error",
        });
        const payload = resetRes.ok ? await resetRes.json() : { error: "reset_failed" };
        const body = `${cb}(${JSON.stringify(payload)});`;
        res.writeHead(resetRes.ok ? 200 : resetRes.status, {
          "content-type": "application/javascript; charset=utf-8",
          "cache-control": "no-store",
        });
        res.end(body);
        return;
      }
      let filePath = url.pathname === "/" ? "/index.html" : url.pathname;
      const safe = path.normalize(filePath).replace(/^(\.\.[/\\])+/, "");
      const disk = path.join(appDir, safe);
      if (!disk.startsWith(appDir) || !fs.existsSync(disk) || fs.statSync(disk).isDirectory()) {
        res.writeHead(404);
        res.end("not found");
        return;
      }
      let body = fs.readFileSync(disk);
      if (safe.endsWith("index.html")) body = Buffer.from(injectHtml(body.toString("utf8"), apiOrigin, port), "utf8");
      res.writeHead(200, { "content-type": mime[path.extname(disk)] || "application/octet-stream", "cache-control": "no-store" });
      res.end(body);
    } catch (err) {
      res.writeHead(500);
      res.end(String(err.message || err));
    }
  });
  server.listen(port, "127.0.0.1", () => {
    console.log(JSON.stringify({ app: `http://127.0.0.1:${port}/`, gov_api: apiOrigin }));
  });
};

main().catch((err) => {
  console.error(err);
  process.exit(1);
});