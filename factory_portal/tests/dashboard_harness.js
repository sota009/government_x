"use strict";
// Drives static/dashboard.js without a browser or network: every GET is answered from the scenario.
// Usage: node dashboard_harness.js PATH_TO_dashboard.js   (JSON scenario on stdin, JSON result on stdout)
// scenario: {config: {repo, operator}, sessions: [{issue, known?, snapshot?, rounds: [{now, routes: {URL: {status, body, headers} | "NETWORK"}}]}]}
// A session is one page load (its own tracker). A URL that is not in `routes` answers 404.
const dashboard = require(require("path").resolve(process.argv[2]));
const { webcrypto } = require("crypto");

async function digest(text) {
  const hash = await webcrypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Buffer.from(hash).toString("hex").slice(0, 12);
}

async function runSession(config, session) {
  let round = null;
  const fetch = async (url, init) => {
    round.requests.push({ url, method: (init && init.method) || "GET", headers: Object.keys((init && init.headers) || {}) });
    const route = url in round.routes ? round.routes[url] : { status: 404, body: { message: "Not Found" } };
    if (route === "NETWORK") throw new TypeError("Failed to fetch");
    const headers = Object.assign({ "x-ratelimit-remaining": "50", "x-ratelimit-reset": String(Math.floor(round.now / 1000) + 1800) },
      route.headers || {});
    return {
      status: route.status || 200,
      headers: { get: (name) => (name.toLowerCase() in headers ? headers[name.toLowerCase()] : null) },
      json: async () => { if (route.text !== undefined) return JSON.parse(route.text); return route.body; },
      text: async () => (route.text !== undefined ? route.text : JSON.stringify(route.body)),
    };
  };
  const tracker = dashboard.createTracker({
    repo: config.repo, operator: config.operator, issue: session.issue, fetch, digest, now: () => round.now,
    known: session.known, limitedUntil: session.limitedUntil,
  });
  if (session.snapshot) tracker.seed(dashboard.readSnapshot(session.snapshot, config.repo, session.issue));
  const out = [];
  let failures = 0;
  for (const spec of session.rounds) {
    round = { now: spec.now, routes: spec.routes, requests: [] };
    if (spec.list) {
      out.push({ list: await tracker.listRequests(), requests: round.requests });
      continue;
    }
    if (spec.snapshot) tracker.seed(dashboard.readSnapshot(spec.snapshot, config.repo, session.issue));
    const view = dashboard.derive(await tracker.collect(), config);
    failures = view.errors.length ? failures + 1 : 0;
    out.push({ view, requests: round.requests, delay: dashboard.nextDelay(view, round.now, failures, Boolean(spec.snapshot)) });
  }
  return { rounds: out, known: tracker.known };
}

async function main() {
  let input = "";
  for await (const chunk of process.stdin) input += chunk;
  const scenario = JSON.parse(input);
  const sessions = [];
  for (const session of scenario.sessions) sessions.push(await runSession(scenario.config, session));
  process.stdout.write(JSON.stringify({
    sessions, release: dashboard.RELEASE, artifacts: dashboard.ARTIFACTS, ciCheck: dashboard.CI_CHECK, ciChildren: dashboard.CI_CHILDREN,
    titles: (scenario.titles || []).map(([number, title]) => dashboard.displayTitle(number, title)),
    stages: dashboard.STAGES, params: (scenario.params || []).map((p) => dashboard.parseIssueParam(p)),
    specTexts: (scenario.specTexts || []).map((t) => dashboard.specText(t)),
    indexes: (scenario.indexes || []).map((payload) => dashboard.readSnapshotIndex(payload, scenario.config.repo)),
  }));
}

main().catch((error) => { console.error(error); process.exit(1); });
