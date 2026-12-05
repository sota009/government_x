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
  ["capPicker", "tooLong", "copySource"].forEach((id) => { document.getElementById(id).hidden = true; });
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
    fetch: async (url) => {
      fetched.push(url);
      if (!scenario.catalog) throw new Error("offline");
      return { ok: true, json: async () => scenario.catalog };
    },
  };
  await portal.init(env);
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
