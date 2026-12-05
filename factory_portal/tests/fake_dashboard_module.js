"use strict";
// Stands in for static/dashboard.js in the collector's tests: the same createTracker surface
// (listRequests, collect, known), with one API read and one raw read per issue. What the scenario
// answers for an issue is stored in `known` as it is, so a test can hand the collector hostile values.
function createTracker(options) {
  const api = `https://api.github.com/repos/${options.repo}`;
  const raw = `https://raw.githubusercontent.com/${options.repo}`;
  const known = options.known && typeof options.known === "object" ? options.known : {};
  const seen = JSON.parse(JSON.stringify(known));

  async function listRequests() {
    const response = await options.fetch(`${api}/issues?labels=target%3Aapp`, { headers: { Accept: "application/vnd.github+json" } });
    if (response.status !== 200) return { error: { kind: response.status === 403 ? "rate" : "server", status: response.status } };
    return { data: (await response.json()).map((item) => ({ number: item.number, title: item.title, state: item.state, createdAt: item.created_at })) };
  }

  async function collect() {
    const errors = [];
    const response = await options.fetch(`${api}/issues/${options.issue}`, { headers: { Accept: "application/vnd.github+json" } });
    const remaining = parseInt(response.headers.get("x-ratelimit-remaining"), 10);
    if (response.status === 200) {
      known.issue = { data: await response.json(), at: options.now(), tag: "" };
      known.digest = { data: await options.digest("abc"), at: options.now(), tag: "" };
      known.before = { data: seen, at: options.now(), tag: "" };
    } else errors.push({ key: "issue", kind: response.status === 403 ? "rate" : "server", status: response.status });
    const file = await options.fetch(`${raw}/0123456789abcdef0123456789abcdef01234567/app/service.json`, {});
    if (file.status === 200) known.artifact = { data: { present: true }, at: options.now(), tag: "" };
    return { issueNumber: options.issue, at: options.now(), errors, rate: Number.isFinite(remaining) ? { remaining, resetAt: 0 } : null };
  }

  return { collect, listRequests, known };
}

module.exports = { createTracker };
