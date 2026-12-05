"use strict";
// Snapshots of the dashboard's evidence, read from GitHub by a trusted collector instead of the visitor's browser.
//
//   node factory_portal/dashboard_data.js collect --out DIRECTORY [--issue N]... [--every SECONDS]
//   node factory_portal/dashboard_data.js verify DIRECTORY
//
// The statuses are not modelled here. The collector drives createTracker of factory_portal/static/dashboard.js
// (the page's own reader) and stores the tracker's state, so the page decides from the same facts either way.
//
//   DIRECTORY/index.json      {version, repo, generatedAt, refreshSeconds, requests}
//   DIRECTORY/issue-<n>.json  {version, repo, issue, generatedAt, known}
//
// generatedAt is epoch milliseconds. `known` is the tracker's state: normalized, size-limited facts, each with
// the time it was read. No issue or pull request body is stored. The token (GITHUB_TOKEN or GH_TOKEN, optional)
// is sent to api.github.com only, is never written, and a file that contains anything token shaped is refused.
const fs = require("fs");
const path = require("path");
const { createHash } = require("crypto");

const VERSION = 1;
const REPO = "sota009/government_x"; // fixed and public (the same value as factory_portal.build.REPO)
const OPERATOR = "o-shina"; // the factory's service login (factory/README.md)
const API_ORIGIN = "https://api.github.com";
const RAW_ORIGIN = "https://raw.githubusercontent.com";
const DEFAULT_MODULE = path.join(__dirname, "static", "dashboard.js");
const INDEX = "index.json";
const ISSUE_FILE = /^issue-([1-9]\d{0,6})\.json$/;
const MAX_ISSUES = 20;
const MAX_FILE_BYTES = 256 * 1024;
const MAX_STRING = 400;
const MAX_ITEMS = 500;
const MAX_KEYS = 400;
const MAX_DEPTH = 10;
const RATE_RESERVE = 100; // calls left for the factory itself when the quota is shared
const DEFAULT_REFRESH_SECONDS = 900;
const SECRET = /(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)/;

class DataError extends Error {}

// ---------------------------------------------------------------- what may be written

function cleanString(value, repo) {
  // eslint-disable-next-line no-control-regex
  const text = value.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "").slice(0, MAX_STRING);
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(text) && !(text.startsWith(`https://github.com/${repo}/`) && !/[\s"<>]/.test(text))) return "";
  return text;
}

/** A bounded copy that holds only JSON values; links that do not point into the repository become "". */
function sanitize(value, repo, depth) {
  const level = depth || 0;
  if (value === null || typeof value === "boolean") return value;
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "string") return cleanString(value, repo);
  if (level >= MAX_DEPTH || typeof value !== "object") return null;
  if (Array.isArray(value)) return value.slice(0, MAX_ITEMS).map((item) => sanitize(item, repo, level + 1));
  const out = {};
  for (const key of Object.keys(value).slice(0, MAX_KEYS)) {
    if (key === "__proto__" || key.length > 200) continue;
    const item = value[key];
    if (item === undefined || typeof item === "function") continue;
    out[key] = sanitize(item, repo, level + 1);
  }
  return out;
}

function encode(document, token) {
  const text = `${JSON.stringify(document)}\n`;
  if (Buffer.byteLength(text) > MAX_FILE_BYTES) throw new DataError("the snapshot is larger than the limit");
  if (SECRET.test(text) || (token && text.includes(token))) throw new DataError("the snapshot contains something token shaped");
  return text;
}

function requestEntry(raw) {
  return {
    number: raw.number, title: typeof raw.title === "string" ? raw.title : "",
    state: typeof raw.state === "string" ? raw.state : "", createdAt: typeof raw.createdAt === "string" ? raw.createdAt : "",
  };
}

function checkDocument(name, document, repo) {
  const plain = (value) => value && typeof value === "object" && !Array.isArray(value);
  if (!plain(document) || document.version !== VERSION || document.repo !== repo) throw new DataError(`${name}: not a version ${VERSION} snapshot of ${repo}`);
  if (!Number.isSafeInteger(document.generatedAt) || document.generatedAt <= 0) throw new DataError(`${name}: generatedAt is not a time`);
  if (name === INDEX) {
    if (!Array.isArray(document.requests) || document.requests.length > MAX_ISSUES) throw new DataError(`${name}: requests is not a short list`);
    if (!Number.isSafeInteger(document.refreshSeconds) || document.refreshSeconds <= 0) throw new DataError(`${name}: refreshSeconds is not a duration`);
    for (const item of document.requests) {
      if (!plain(item) || !Number.isSafeInteger(item.number) || item.number <= 0) throw new DataError(`${name}: a request has no issue number`);
    }
    return;
  }
  const match = ISSUE_FILE.exec(name);
  if (!match || document.issue !== Number(match[1]) || !plain(document.known)) throw new DataError(`${name}: not the snapshot of that issue`);
}

/** Reads a directory of snapshots and fails unless every file is one this collector could have written. */
function verify(dir, repo) {
  const names = fs.readdirSync(dir).sort();
  if (!names.includes(INDEX)) throw new DataError(`${INDEX} is missing`);
  const issues = [];
  for (const name of names) {
    const file = path.join(dir, name);
    if (name !== INDEX && !ISSUE_FILE.test(name)) throw new DataError(`${name}: unexpected file`);
    const stat = fs.lstatSync(file);
    if (!stat.isFile() || stat.size > MAX_FILE_BYTES) throw new DataError(`${name}: not a regular file within the size limit`);
    const text = fs.readFileSync(file, "utf8");
    if (SECRET.test(text)) throw new DataError(`${name}: contains something token shaped`);
    let document;
    try {
      document = JSON.parse(text);
    } catch (error) {
      throw new DataError(`${name}: not JSON`);
    }
    checkDocument(name, document, repo);
    if (JSON.stringify(sanitize(document, repo)) !== JSON.stringify(document)) throw new DataError(`${name}: holds a value the collector does not write`);
    if (name !== INDEX) issues.push(document.issue);
  }
  const listed = JSON.parse(fs.readFileSync(path.join(dir, INDEX), "utf8")).requests.map((item) => item.number);
  if (issues.length > MAX_ISSUES) throw new DataError("more issue snapshots than the limit");
  return { files: names, issues, listed };
}

// ---------------------------------------------------------------- collecting

function writeAtomic(file, text) {
  const tmp = `${file}.tmp-${process.pid}`;
  fs.writeFileSync(tmp, text, { encoding: "utf8", mode: 0o644 });
  fs.renameSync(tmp, file);
}

function previousKnown(dir, issue, repo) {
  try {
    const document = JSON.parse(fs.readFileSync(path.join(dir, `issue-${issue}.json`), "utf8"));
    checkDocument(`issue-${issue}.json`, document, repo);
    return sanitize(document, repo).known;
  } catch (error) {
    return {};
  }
}

// The address must be unchanged by the URL parser (so no `..` segment) and hold no encoded dot, slash or backslash.
function allowedOrigin(url) {
  if (typeof url !== "string" || /%2e|%2f|%5c|\\/i.test(url)) return "";
  let parsed;
  try {
    parsed = new URL(url);
  } catch (error) {
    return "";
  }
  if (parsed.username || parsed.password || parsed.href !== url) return "";
  if (parsed.origin === API_ORIGIN && parsed.pathname.startsWith(`/repos/${REPO}/`)) return API_ORIGIN;
  if (parsed.origin === RAW_ORIGIN && parsed.pathname.startsWith(`/${REPO}/`)) return RAW_ORIGIN;
  return "";
}

/** GET only. The token goes to the API origin alone; the raw origin serves the public files without it. */
function trustedFetch(fetchImpl, token, counter) {
  return (url, init) => {
    const origin = allowedOrigin(url);
    if (!origin) return Promise.reject(new DataError("the collector reads only the fixed repository"));
    counter.calls += 1;
    const headers = Object.assign({}, (init && init.headers) || {});
    if (token && origin === API_ORIGIN) headers.Authorization = `Bearer ${token}`;
    return fetchImpl(url, { method: "GET", headers, redirect: "error" });
  };
}

async function digest(text) {
  return createHash("sha256").update(text, "utf8").digest("hex").slice(0, 12);
}

/**
 * One round: lists the app requests, reads each with the page's own tracker and writes the snapshots.
 * options: out, dashboard (the loaded module), fetch, now() -> ms, token, issues (admin selection, optional),
 *          refreshSeconds, log(text)
 * Nothing is written when the list cannot be read: the files of the last good round stay, with their time.
 */
async function collectOnce(options) {
  const { out, dashboard, now } = options;
  const log = options.log || (() => {});
  const token = options.token || "";
  const counter = { calls: 0 };
  const fetch = trustedFetch(options.fetch, token, counter);
  const tracker = (issue, known) => dashboard.createTracker({ repo: REPO, operator: OPERATOR, issue, fetch, now, digest, known });

  const listed = await tracker(0, {}).listRequests();
  if (!listed.data) throw new DataError(`the list of app requests could not be read (${(listed.error && listed.error.kind) || "unknown"})`);
  const all = listed.data.filter((item) => item && Number.isSafeInteger(item.number) && item.number > 0);
  const wanted = options.issues && options.issues.length ? options.issues : null;
  let requests = wanted ? all.filter((item) => wanted.includes(item.number)) : all;
  for (const number of wanted || []) {
    if (!requests.some((item) => item.number === number)) requests.push({ number, title: "", state: "", createdAt: "" });
  }
  requests = requests.slice(0, MAX_ISSUES).map(requestEntry).filter((item) => !SECRET.test(JSON.stringify(item)));

  fs.mkdirSync(out, { recursive: true });
  const written = [];
  const kept = [];
  let low = false;
  for (const request of requests) {
    const name = `issue-${request.number}.json`;
    if (low) {
      if (fs.existsSync(path.join(out, name))) kept.push(request.number);
      continue;
    }
    const before = JSON.stringify(previousKnown(out, request.number, REPO));
    const one = tracker(request.number, JSON.parse(before));
    const snap = await one.collect();
    // A request closed as not planned was withdrawn: it is not listed, and a snapshot of it is not kept
    // (the removal below takes an earlier one away).
    const read = one.known.issue && one.known.issue.data;
    if (read && read.state === "closed" && read.stateReason === "not_planned") {
      log(`#${request.number}: closed as not planned; not published`);
      continue;
    }
    const blocked = (snap.errors || []).some((error) => error.kind === "rate");
    low = blocked || Boolean(snap.rate && snap.rate.remaining < RATE_RESERVE);
    const document = sanitize({ version: VERSION, repo: REPO, issue: request.number, generatedAt: now(), known: one.known }, REPO);
    // Every fact carries the time it was read, so an unchanged state means that nothing was read this time.
    if (!Object.keys(document.known).length || JSON.stringify(document.known) === before) {
      log(`#${request.number}: nothing new could be read; the earlier snapshot, if any, is left as it is`);
      if (fs.existsSync(path.join(out, name))) kept.push(request.number);
      continue;
    }
    try {
      writeAtomic(path.join(out, name), encode(document, token));
      written.push(request.number);
    } catch (error) {
      if (!(error instanceof DataError)) throw error;
      log(`#${request.number}: not written (${error.message})`);
      fs.rmSync(path.join(out, name), { force: true });
    }
  }
  const have = requests.filter((request) => written.includes(request.number) || kept.includes(request.number));
  const index = sanitize({
    version: VERSION, repo: REPO, generatedAt: now(), refreshSeconds: options.refreshSeconds || DEFAULT_REFRESH_SECONDS, requests: have,
  }, REPO);
  writeAtomic(path.join(out, INDEX), encode(index, token));
  // A snapshot of an issue that is no longer listed is removed, so that it is not offered as current.
  for (const name of fs.readdirSync(out)) {
    const match = ISSUE_FILE.exec(name);
    if (match && !have.some((request) => request.number === Number(match[1]))) fs.rmSync(path.join(out, name), { force: true });
  }
  return { written, kept, calls: counter.calls, low };
}

// ---------------------------------------------------------------- command line

function parseArgs(argv) {
  const args = { command: argv[0], issues: [], out: "", every: 0, refreshSeconds: 0, module: DEFAULT_MODULE, dir: "" };
  const number = (value, name) => {
    if (!/^[1-9]\d{0,6}$/.test(value || "")) throw new DataError(`${name} needs a positive whole number`);
    return Number(value);
  };
  for (let i = 1; i < argv.length; i += 1) {
    const flag = argv[i];
    if (flag === "--out") args.out = argv[++i] || "";
    else if (flag === "--issue") args.issues.push(number(argv[++i], flag));
    else if (flag === "--every") args.every = number(argv[++i], flag);
    else if (flag === "--refresh-seconds") args.refreshSeconds = number(argv[++i], flag);
    else if (flag === "--dashboard-module") args.module = path.resolve(argv[++i] || "");
    else if (!flag.startsWith("--") && args.command === "verify" && !args.dir) args.dir = flag;
    else throw new DataError(`unknown argument: ${flag}`);
  }
  if (args.command === "collect" && !args.out) throw new DataError("collect needs --out DIRECTORY");
  if (args.command === "verify" && !args.dir) throw new DataError("verify needs a DIRECTORY");
  if (!["collect", "verify"].includes(args.command)) throw new DataError("usage: dashboard_data.js collect --out DIRECTORY [--issue N]... [--every SECONDS] | verify DIRECTORY");
  return args;
}

/** env: {argv, env, fetch, now, log, sleep(ms)}. Returns the exit code. */
async function main(env) {
  const log = env.log;
  let args;
  try {
    args = parseArgs(env.argv);
    if (args.command === "verify") {
      const result = verify(args.dir, REPO);
      log(`verified ${result.files.length} files (${result.issues.length} issues)`);
      return 0;
    }
    if (!fs.existsSync(args.module)) throw new DataError(`the dashboard module is not there: ${path.basename(args.module)}`);
  } catch (error) {
    if (!(error instanceof DataError)) throw error;
    log(`error: ${error.message}`);
    return 2;
  }
  const dashboard = require(args.module);
  const token = env.env.GITHUB_TOKEN || env.env.GH_TOKEN || "";
  const refreshSeconds = args.refreshSeconds || args.every || DEFAULT_REFRESH_SECONDS;
  for (;;) {
    let code = 0;
    try {
      const result = await collectOnce({
        out: args.out, dashboard, fetch: env.fetch, now: env.now, token, issues: args.issues, refreshSeconds, log,
      });
      log(`${new Date(env.now()).toISOString()} wrote ${result.written.length} issues, kept ${result.kept.length}, ${result.calls} requests${result.low ? " (stopped early: the quota is low)" : ""}`);
    } catch (error) {
      if (!(error instanceof DataError)) throw error;
      log(`error: ${error.message}; the earlier snapshots are left as they are`);
      code = 1;
    }
    if (!args.every) return code;
    await env.sleep(args.every * 1000);
  }
}

module.exports = { VERSION, REPO, OPERATOR, MAX_ISSUES, MAX_FILE_BYTES, RATE_RESERVE, sanitize, verify, allowedOrigin, collectOnce, main, DataError };

if (require.main === module) {
  main({
    argv: process.argv.slice(2), env: process.env, fetch: (url, init) => globalThis.fetch(url, init), now: () => Date.now(),
    log: (text) => console.error(text), sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  }).then((code) => process.exit(code), (error) => {
    console.error(error);
    process.exit(1);
  });
}
