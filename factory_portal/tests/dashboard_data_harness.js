"use strict";
// Runs factory_portal/dashboard_data.js without a network: every GET is answered from the scenario.
// Usage: node dashboard_data_harness.js PATH_TO_dashboard_data.js   (JSON scenario on stdin, JSON result on stdout)
// scenario: {argv, env, now, rounds, routes: {URL: {status, body, headers}}}. A URL that is not in `routes` answers 404.
// With --every the collector sleeps between rounds; the harness stops it after `rounds` rounds (default 1).
const collector = require(require("path").resolve(process.argv[2]));

async function main() {
  let input = "";
  for await (const chunk of process.stdin) input += chunk;
  const scenario = JSON.parse(input);
  const requests = [];
  const log = [];
  let clock = scenario.now || 1000;
  let sleeps = 0;
  const stop = new Error("stop");
  const fetch = async (url, init) => {
    requests.push({ url, method: init.method, redirect: init.redirect, authorization: (init.headers || {}).Authorization || "" });
    const route = url in scenario.routes ? scenario.routes[url] : { status: 404, body: { message: "Not Found" } };
    const headers = Object.assign({ "x-ratelimit-remaining": "4000" }, route.headers || {});
    return {
      status: route.status || 200,
      headers: { get: (name) => (name.toLowerCase() in headers ? headers[name.toLowerCase()] : null) },
      json: async () => route.body,
      text: async () => JSON.stringify(route.body),
    };
  };
  let code;
  try {
    code = await collector.main({
      argv: scenario.argv, env: scenario.env || {}, fetch, now: () => (clock += 1), log: (text) => log.push(text),
      sleep: async () => {
        sleeps += 1;
        if (sleeps >= (scenario.rounds || 1)) throw stop;
      },
    });
  } catch (error) {
    if (error !== stop) throw error;
    code = "stopped";
  }
  process.stdout.write(JSON.stringify({ code, log, requests, sleeps }));
}

main().catch((error) => { console.error(error); process.exit(1); });
