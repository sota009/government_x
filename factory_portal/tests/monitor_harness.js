"use strict";
// Runs the part of static/monitor.js that needs no browser: what a view of dashboard.js becomes in the monitor.
// Usage: node monitor_harness.js PATH_TO_monitor.js   (JSON {views, texts, ids} on stdin, JSON on stdout)
const monitor = require(require("path").resolve(process.argv[2]));

async function main() {
  let input = "";
  for await (const chunk of process.stdin) input += chunk;
  const scenario = JSON.parse(input);
  process.stdout.write(JSON.stringify({
    hooks: monitor.HOOKS, globals: monitor.GLOBALS, unmeasured: monitor.UNMEASURED,
    events: (scenario.views || []).map((view) => monitor.toEvents(view)),
    lines: (scenario.views || []).map((view) => monitor.runLine(view, { state: "open" })),
    board: (scenario.views || []).map((view) => monitor.boardState(view)),
    tops: (scenario.views || []).map((view) => monitor.top(view, view ? view.issueNumber : 7, "factory-ci")),
    guard: monitor.GUARD,
    shown: (scenario.views || []).length ? monitor.runItems((scenario.views || []).filter(Boolean).map((view) => ({ number: view.issueNumber })),
      (number) => (scenario.views || []).find((view) => view && view.issueNumber === number)).map((item) => item.number) : [],
    laws: (scenario.laws || []).map((name) => monitor.lawName(name)),
    lists: (scenario.lists || []).reduce((seen, step) => {
      const last = seen.length ? seen[seen.length - 1] : { items: [], problem: "" };
      return [...seen, monitor.mergeList(last.items, step.fresh, step.fallback, step.problem)];
    }, []),
    delays: (scenario.failures || []).map((count) => monitor.listDelay(count)),
    texts: (scenario.texts || []).map((text) => monitor.clean(text)),
    runs: (scenario.ids || []).map((id) => monitor.issueOf(id)),
  }));
}

main().catch((error) => {
  process.stderr.write(String(error && error.stack ? error.stack : error));
  process.exit(1);
});
