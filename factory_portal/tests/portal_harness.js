"use strict";
// Drives static/portal.js without a browser or network: a stub DOM, storage, clipboard and location.
// Usage: node portal_harness.js PATH_TO_portal.js   (JSON scenario on stdin, JSON result on stdout)
const portal = require(require("path").resolve(process.argv[2]));

function element(id) {
  const listeners = {};
  return {
    id, hidden: false, value: "", textContent: "", checked: false, children: [], focused: false, selected: false,
    addEventListener(type, fn) { listeners[type] = fn; },
    fire(type, event) { return listeners[type] && listeners[type](event || { preventDefault() {} }); },
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = nodes; },
    focus() { this.focused = true; },
    select() { this.selected = true; },
  };
}

async function run(scenario) {
  const els = {};
  const document = {
    getElementById: (id) => (els[id] = els[id] || element(id)),
    createElement: (tag) => element(tag),
    querySelectorAll: () => (els.capList ? els.capList.children.map((label) => label.children[0]) : []),
  };
  ["capPicker", "tooLong", "copySource", "capNotice"].forEach((id) => { document.getElementById(id).hidden = true; });
  const catalogs = scenario.catalogs || [scenario.catalog];
  let release = () => {};
  const store = Object.assign({}, scenario.storage || {});
  const opened = [];
  const copied = [];
  const fetched = [];
  const env = {
    document,
    config: scenario.config,
    location: { assign: (url) => opened.push(url) },
    storage: { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = v; } },
    clipboard: {
      writeText: async (text) => { if (scenario.clipboardFails) throw new Error("denied"); copied.push(text); },
    },
    // "catalogs" lists what each successive request gets: a catalog, null (offline) or "pending".
    fetch: (url) => {
      const answer = catalogs[Math.min(fetched.length, catalogs.length - 1)];
      fetched.push(url);
      if (answer === "pending") return new Promise((resolve) => { release = () => resolve({ ok: true, json: async () => scenario.catalog }); });
      if (!answer) return Promise.reject(new Error("offline"));
      return Promise.resolve({ ok: true, json: async () => answer });
    },
    wait: () => (scenario.timeoutFires ? Promise.resolve() : new Promise(() => {})),
  };
  const state = () => ({
    submitDisabled: !!els.submit.disabled, noticeHidden: els.capNotice.hidden, pickerHidden: els.capPicker.hidden,
    summary: els.capSummary.textContent, opened: opened.slice(),
  });
  const started = portal.init(env);
  let whileLoading = null;
  if (catalogs[0] === "pending" && !scenario.timeoutFires) {
    els.requestForm.fire("submit");
    whileLoading = state();
    release();
  }
  await started;
  await new Promise((resolve) => setImmediate(resolve));
  const settled = state();
  if (scenario.retry) { await els.capRetry.fire("click"); }
  const restoredText = els.text.value;
  const boxes = () => document.querySelectorAll();
  const restoredChecked = boxes().filter((b) => b.checked).map((b) => b.value);
  if (scenario.text !== undefined) { els.text.value = scenario.text; els.text.fire("input"); }
  (scenario.check || []).forEach((id) => {
    const box = boxes().find((b) => b.value === id);
    if (box) { box.checked = true; box.fire("change"); }
  });
  if (scenario.submit !== false) els.requestForm.fire("submit");
  if (scenario.copy) await els.copy.fire("click");
  return {
    restoredText, restoredChecked, opened, copied, fetched,
    rendered: boxes().map((b) => b.value),
    pickerHidden: els.capPicker.hidden,
    pickerOpen: !!els.capPicker.open,
    whileLoading, settled, final: state(),
    tooLongHidden: els.tooLong.hidden,
    copySource: els.copySource.value,
    copySourceHidden: els.copySource.hidden,
    copySourceSelected: els.copySource.selected,
    draft: store[portal.DRAFT_KEY] ? JSON.parse(store[portal.DRAFT_KEY]) : null,
  };
}

let input = "";
process.stdin.on("data", (chunk) => { input += chunk; });
process.stdin.on("end", async () => {
  const scenario = JSON.parse(input);
  process.stdout.write(JSON.stringify(scenario.plan
    ? portal.plan(scenario.config, scenario.plan.text, scenario.plan.selected, scenario.plan.catalogIds)
    : await run(scenario)));
});
