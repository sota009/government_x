/* Puts this repository's real requests into the Gov factory monitor (the page and scripts of gov/demo).
 *
 * The monitor page is gov/demo/dashboard.html, unchanged. This file runs after its dashboard-app.js and
 * replaces that script's sample inputs: the runs are the target:app Issues, the events are what dashboard.js
 * read from GitHub for the selected Issue. Panels the factory does not measure say so; nothing is filled in.
 * HOOKS names every function of dashboard-app.js this file replaces (a test checks they still exist).
 */
(() => {
  "use strict";

  const HOOKS = [
    "loadEventLogs", "render", "mountRunList", "setActiveRun", "updateRunChrome", "renderPromotion",
    "renderFactoryStages", "renderCompactTimeline", "renderComparePanel", "renderOperations", "renderJourney",
    "renderConsentMcp", "renderManifest", "buildEvidencePack", "buildPaletteExtras", "taskState",
  ];
  const GLOBALS = ["RUNS", "LOG_URLS", "activeRunId", "runCapabilities", "capabilityCatalog", "pipelineController"];
  const UNMEASURED = "not measured";
  // The build hides the parts of the page whose first text is the sample's until this file has replaced it.
  const GUARD = "factory-live-guard";
  const ACTIONS = "GitHub Actions";

  // The demo scripts write some of these strings with innerHTML, so nothing that can open a tag,
  // an attribute or an entity is passed on.
  const clean = (value, max) => String(value === null || value === undefined ? "" : value)
    .replace(/[<>&"'`\\\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim().slice(0, max || 300);
  const runId = (number) => `issue_${number}`;
  const issueOf = (id) => (/^issue_[1-9][0-9]{0,8}$/.test(String(id)) ? Number(String(id).slice(6)) : 0);
  const iso = (value) => {
    const ms = typeof value === "number" ? value : Date.parse(value || "");
    return Number.isFinite(ms) && ms > 0 ? new Date(ms).toISOString() : "";
  };

  /**
   * What dashboard.js confirmed for one Issue, as the events the board, the log and the replay show.
   * In the order of the factory's flow, each with the time GitHub records for it; a record that carries no time
   * of its own stands at the time of the one before it. Nothing is written for what has not happened.
   */
  function toEvents(view) {
    if (!view || !view.issue) return [];
    const id = runId(view.issueNumber);
    const out = [];
    const add = (when, name, actor, status, detail, stage, attempt) => {
      const ts = iso(when) || (out.length ? out[out.length - 1].ts : "");
      if (!ts) return;
      out.push({
        ts, run_id: id, task_id: id, event: name, actor: clean(actor, 60) || "GitHub", status, detail: clean(detail, 300),
        attempt: attempt || null, gate: null, stage,
      });
    };
    const happened = (stage) => ["done", "running", "failed"].includes(stage.state);
    const review = view.review;
    for (const stage of view.stages) {
      const fail = stage.state === "failed";
      if (stage.id === "intake") add(stage.when, "task_created", stage.actor, "ok", stage.detail, "request");
      if (stage.id === "review" && review) {
        const pr = `PR #${review.pr}`;
        if (review.verdict === "approved" || review.verdict === "changes") {
          add(review.verdictAt, "attempt_finished", review.reviewer, review.verdict === "approved" ? "pass" : "fail",
            `${pr} independent review: ${review.verdictText}`, "gov_check", 1);
        }
        if (review.ci === "pass" || review.ci === "fail") add(review.ciAt, "ci_result", ACTIONS, review.ci, `${pr} CI: ${review.ciText}`, "ci");
        else if (review.ci === "running" || review.ci === "children") add(review.ciAt, "attempt_started", `${ACTIONS} · CI`, "ok", `${pr} CI: ${review.ciText}`, "ci", 1);
      }
      if (!happened(stage)) continue;
      if (stage.id === "spec") add(stage.when, "attempt_finished", stage.actor, fail ? "fail" : "ok", stage.detail, "plan", 1);
      if (stage.id === "pr") {
        add(stage.when, stage.state === "running" ? "attempt_started" : "attempt_finished", stage.actor,
          fail ? "fail" : "ok", stage.detail, "build", 1);
      }
      if (stage.id === "merge" && stage.state === "done") add(stage.when, "deploy", stage.actor || "GitHub", "ok", `merge · ${stage.detail}`, "merge");
      if (stage.id === "dev" || stage.id === "production") {
        const where = stage.id === "dev" ? "deploy_dev" : "production";
        // The board reads the word "production" in the text of a release event as the last column. The card is
        // narrow: it gets the result, the overview and the evidence page have the full sentence.
        const short = `${stage.id} · ${stage.label} ${stage.stateLabel}`;
        if (stage.state === "done") add(stage.when, "deploy", ACTIONS, "ok", short, where);
        else add(stage.when, stage.state === "running" ? "attempt_started" : "attempt_finished", `${ACTIONS} · ${stage.id}`, fail ? "fail" : "ok", short, where, 1);
      }
    }
    return out.map((made, index) => ({ made, index }))
      .sort((x, y) => Date.parse(x.made.ts) - Date.parse(y.made.ts) || x.index - y.index).map((x) => x.made);
  }

  /** The run list after one more read of it: a read that failed keeps the list and says so, the next good one clears that. */
  function mergeList(current, fresh, fallback, problem) {
    if (Array.isArray(fresh)) return { items: fresh, problem: "" };
    return { items: Array.isArray(fallback) && fallback.length ? fallback : current, problem };
  }

  // The compliance profile cites some laws by their Japanese names; the matrix prints an English name and
  // keeps the link to the citation itself.
  const LAW_NAMES = {
    "個人情報保護法": "Act on the Protection of Personal Information (Japan)",
    "デジタル庁ワンスオンリー": "Digital Agency once-only policy (Japan)",
    "行政手続オンライン化法（ワンスオンリー）": "Act on Online Administrative Procedures, once-only (Japan)",
    "番号法（マイナンバー法）": "My Number Act (Japan)",
    "個人情報保護法 — 利用目的の限定": "Act on the Protection of Personal Information, purpose limitation (Japan)",
  };
  const lawName = (name) => (Object.prototype.hasOwnProperty.call(LAW_NAMES, name) ? LAW_NAMES[name] : "Citation recorded in Japanese (open the link)");

  /** The runs: the listed requests without those a reading shows to be withdrawn (closed as not planned). */
  const isCancelled = (view) => Boolean(view && view.problem === "cancelled");
  const runItems = (items, viewOf) => items.filter((item) => !isCancelled(viewOf(item.number)));

  /** Milliseconds until the run list is read again while the page is shown. */
  const listDelay = (failures) => Math.min(30, 2 * 2 ** Math.min(failures, 5)) * 60 * 1000;

  /** Where one request stands, for the run list. */
  function runLine(view, item) {
    if (!view || !view.stages || !view.stages.length) return { dot: "", text: item && item.state === "closed" ? "closed" : "open" };
    const total = view.stages.length;
    if (!view.current) return { dot: "ok", text: `${total}/${total} ${view.stages[total - 1].label} · ${view.stages[total - 1].stateLabel}` };
    const failed = view.stages.some((s) => s.state === "failed");
    return { dot: failed ? "warn" : "", text: `${view.position}/${total} ${view.current.label} · ${view.current.stateLabel}` };
  }

  const pillClass = (state) => ({ done: "done", running: "on", failed: "fail" }[state] || "wait");
  const boardState = (view) => {
    if (!view || !view.stages || !view.stages.length) return "queued";
    if (view.stages.some((s) => s.state === "failed")) return "blocked";
    if (!view.current) return "done";
    return view.stages.some((s) => s.state === "running") ? "running" : "queued";
  };

  /** The strip above the page and the status island. Only a request confirmed through production is "ready"/"pass". */
  function top(view, selected, ciCheck) {
    const stages = (view && view.stages) || [];
    const review = view && view.review;
    const failed = stages.some((s) => s.state === "failed");
    const done = stages.length > 0 && !view.current && stages.every((s) => s.state === "done");
    const unread = view ? view.problemText || "—" : selected ? "Loading from GitHub." : "—";
    return {
      branch: selected ? `factory/issue-${selected}${review ? ` · PR #${review.pr}` : ""}` : "—",
      checks: review ? `CI (${ciCheck}): ${review.ciText} · independent review: ${review.verdictText}`
        : stages.length ? stages.find((s) => s.id === "review").detail : "—",
      state: stages.length ? view.summary : unread,
      cls: done ? "ready" : failed ? "blocked" : "",
      reason: stages.length && view.current ? view.current.detail : "",
      island: done ? ["pass", view.summary, ""]
        : stages.length ? [failed ? "fail" : "run", `${view.current.label} · ${view.current.stateLabel}`, `${view.position}/${stages.length}`]
          : ["run", unread, ""],
      running: stages.some((s) => s.state === "running"),
    };
  }

  const api = { HOOKS, GLOBALS, UNMEASURED, GUARD, clean, runId, issueOf, toEvents, mergeList, listDelay, runItems, lawName, runLine, pillClass, boardState, top };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (typeof window === "undefined" || typeof document === "undefined") return;
  window.FactoryMonitor = api;

  const F = window.FactoryDashboard;
  const config = window.FACTORY_PORTAL_CONFIG || {};
  const repo = config.repo;
  const operator = config.operator;
  if (!F || !repo || HOOKS.some((name) => typeof window[name] !== "function")) {
    // Without the collector or the demo's functions there is nothing real to show: say so instead of the sample.
    window.loadEventLogs = async () => [];
    const meta = document.getElementById("meta");
    if (meta) meta.textContent = "The live data could not be loaded.";
    return;
  }

  const $ = (id) => document.getElementById(id);
  const el = (tag, attrs, children) => {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (key === "text") node.textContent = value;
      else if (value !== false && value !== null && value !== undefined) node.setAttribute(key, value);
    }
    for (const child of children || []) if (child) node.append(child);
    return node;
  };
  const external = (item, label) => (item && typeof item.url === "string" && item.url.startsWith(`https://github.com/${repo}/`)
    ? el("a", { href: item.url, target: "_blank", rel: "noopener noreferrer", text: label || item.label })
    : el("span", { text: label || (item && item.label) || "" }));
  const clock = (ms) => new Date(ms).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  const stamp = (value) => (iso(value) ? `${iso(value).replace("T", " ").slice(0, 16)} UTC` : "");
  let storage = { getItem: () => null, setItem: () => {} };
  try {
    storage = window.sessionStorage || storage;
  } catch (error) { /* blocked storage: the page works without it */ }
  const load = (key) => {
    try {
      return JSON.parse(storage.getItem(key) || "null");
    } catch (error) {
      return null;
    }
  };
  const save = (key, value) => {
    try {
      storage.setItem(key, JSON.stringify(value));
    } catch (error) { /* storage is optional */ }
  };
  const published = async (name) => {
    const sources = (Array.isArray(config.dataUrls) ? config.dataUrls : []).filter((base) => typeof base === "string"
      && (base.startsWith("/") || base.startsWith(`https://raw.githubusercontent.com/${repo}/`)));
    const read = async (base) => {
      try {
        const res = await window.fetch(base + name, { cache: "no-cache" });
        return res.ok ? await res.json() : null;
      } catch (error) {
        return null;
      }
    };
    return (await Promise.all(sources.map(read))).filter(Boolean);
  };

  const state = { items: [], views: new Map(), selected: 0, view: null, listProblem: "", listed: false, booted: false };
  let generation = 0;
  let timer = null;
  let due = false;
  let listTimer = null;
  let listDue = false;
  let listFailures = 0;

  const viewOf = (number) => (number === state.selected && state.view ? state.view : state.views.get(number) || null);
  const shownItems = () => {
    const items = runItems(state.items, viewOf);
    if (state.selected && !isCancelled(viewOf(state.selected)) && !items.some((item) => item.number === state.selected)) {
      const issue = (state.view && state.view.issue) || {};
      items.unshift({ number: state.selected, title: issue.originalTitle || issue.title || "", state: issue.state || "", createdAt: issue.createdAt || "", user: issue.user || "" });
    }
    return items;
  };

  // Only the selected request has events, and only for what was read about it: the run list does not need
  // any, and an unread request must not put a card on the board.
  const events = () => toEvents(state.view);

  function registerRuns() {
    for (const key of Object.keys(RUNS)) delete RUNS[key];
    for (const item of shownItems()) {
      RUNS[runId(item.number)] = {
        label: clean(`#${item.number} ${F.displayTitle(item.number, item.title)}`, 90), request: `https://github.com/${repo}/issues/${item.number}`,
        blurb: "", live: true,
      };
    }
    const view = state.view;
    const spec = view && view.content ? view.content.spec : null;
    const checks = {};
    for (const cap of (capabilityCatalog && capabilityCatalog.capabilities) || []) for (const check of cap.checks || []) checks[check.id] = "not-run";
    for (const key of Object.keys(runCapabilities)) delete runCapabilities[key];
    if (state.selected) {
      runCapabilities[runId(state.selected)] = {
        capability_ids: spec && spec.state === "recorded" ? spec.capabilities.map((id) => clean(id, 80)) : [],
        checks, sample_note: spec ? (spec.state === "recorded" ? spec.source.label : spec.text) : "Not read",
      };
    }
  }

  function update() {
    if (!state.booted) return;
    registerRuns();
    if (state.selected) activeRunId = runId(state.selected);
    window.render(events());
  }

  // ---- replaced functions of dashboard-app.js -------------------------------------------------------------

  const baseRender = window.render;
  window.loadEventLogs = async () => {
    await ready;
    state.booted = true;
    registerRuns();
    if (state.selected) activeRunId = runId(state.selected);
    return events();
  };
  window.render = (list) => {
    baseRender(list);
    decorate();
  };
  window.buildPaletteExtras = () => [];
  window.renderComparePanel = () => {};
  window.setActiveRun = (id) => {
    const number = issueOf(id);
    if (number && number !== state.selected) select(number, true);
  };
  window.taskState = (_events, taskId) => boardState(viewOf(issueOf(taskId)));

  window.mountRunList = () => {
    const root = $("runList");
    if (!root) return;
    root.replaceChildren(...shownItems().map((item) => {
      const id = runId(item.number);
      const line = runLine(viewOf(item.number), item);
      const button = el("button", { type: "button", class: "run-card", "data-run-id": id, "aria-pressed": id === activeRunId ? "true" : "false" }, [
        el("span", { class: `run-dot ${line.dot}` }),
        el("span", { class: "run-txt" }, [el("strong", { text: `#${item.number} ${F.displayTitle(item.number, item.title)}` }), el("small", { text: line.text })]),
      ]);
      button.addEventListener("click", () => window.setActiveRun(id));
      return button;
    }));
    if (!root.children.length) root.append(el("p", { class: "sub", text: state.listProblem || "No target:app Issue yet." }));
  };

  window.updateRunChrome = () => {
    const sub = $("railSub");
    if (sub) sub.textContent = "compliance monitor · GitHub";
    const title = document.querySelector(".develop-panel > h3");
    if (title) title.textContent = state.selected ? `Work board · #${state.selected}` : "Work board";
  };

  window.renderPromotion = () => {
    const now = top(state.view, state.selected, F.CI_CHECK);
    const set = (id, text, cls) => {
      const node = $(id);
      if (!node) return;
      node.textContent = text;
      if (cls !== undefined) node.className = cls;
    };
    set("promoBranch", now.branch);
    set("promoChecks", now.checks);
    set("promoState", now.state, `promo-state ${now.cls}`.trim());
    set("promoReason", now.reason);
    const widgets = window.MotionDashboard;
    if (!widgets) return;
    if (widgets._sphere) widgets._sphere.setRunning(now.running);
    if (widgets._meter) widgets._meter.updateRun(Array(9).fill("pending"), "—");
    if (widgets._island) widgets._island.set(...now.island);
  };

  window.renderFactoryStages = () => {
    const root = $("factoryStages");
    if (!root) return;
    const view = state.view;
    root.replaceChildren(...((view && view.stages) || []).map((s) => el("span", { class: `stage-pill ${pillClass(s.state)}`, title: s.detail }, [
      el("span", {}, [el("strong", { text: s.label }), el("br"), el("span", { class: "st-label", text: [s.actor, stamp(s.when)].filter(Boolean).join(" · ") })]),
      s.evidence.length ? external(s.evidence[0], s.stateLabel) : el("span", { text: s.stateLabel }),
    ])));
  };

  window.renderCompactTimeline = () => {
    const root = $("compactTimeline");
    if (!root) return;
    const view = state.view;
    root.replaceChildren(...((view && view.stages) || []).map((s) => el("li", {}, [
      el("strong", { text: s.label }), document.createTextNode(" "),
      el("span", { class: `attempt-badge ${s.state === "done" ? "pass" : s.state === "failed" ? "fail" : ""}`, text: s.stateLabel }),
      document.createTextNode(` ${s.detail} `),
      ...s.evidence.flatMap((item) => [external(item), document.createTextNode(" ")]),
    ])));
  };

  window.renderOperations = () => {
    const grid = $("operationsGrid");
    const incidents = $("operationsIncidents");
    if (!grid) return;
    const view = state.view;
    const manifest = view && view.content ? view.content.manifest : null;
    const name = (manifest && manifest.state === "present" && F.english(manifest.appName, "")) || (view && view.issue && view.issue.title) || "";
    const unmeasured = () => el("td", {}, [el("span", { class: "pill pending", text: UNMEASURED })]);
    grid.replaceChildren(...((view && view.stages) || []).filter((s) => s.id === "dev" || s.id === "production").map((s) => el("tr", {}, [
      el("td", {}, [el("strong", { text: name }), el("br"), el("span", { class: "mono", style: "font-size:11px;color:var(--muted)", text: `#${view.issueNumber}` })]),
      el("td", { text: s.id }),
      unmeasured(),
      el("td", { class: "mono", style: "font-size:12px", text: s.state === "done" ? stamp(s.when) || "—" : "—" }),
      el("td", {}, [el("span", { class: `pill ${s.state === "done" ? "pass" : s.state === "failed" ? "fail" : s.state === "running" ? "running" : "pending"}`, text: s.stateLabel }),
        document.createTextNode(" "), ...s.evidence.slice(0, 1).map((item) => external(item))]),
      unmeasured(),
      unmeasured(),
    ])));
    if (incidents) incidents.replaceChildren(el("li", {}, [el("span", { class: "pill pending", text: UNMEASURED }), el("div")]));
  };

  window.renderJourney = () => {
    const root = $("journeyMap");
    if (root) root.replaceChildren(el("p", { class: "hint", text: UNMEASURED }));
  };

  window.renderConsentMcp = () => {
    const ledger = $("consentLedger");
    const tools = $("mcpTools");
    const manifest = state.view && state.view.content ? state.view.content.manifest : null;
    if (ledger) ledger.replaceChildren(el("p", { class: "hint", text: UNMEASURED }));
    if (!tools) return;
    const names = manifest && manifest.state === "present" ? manifest.tools : [];
    tools.replaceChildren(...(names.length ? names.map((tool) => el("article", { class: "mcp-card" }, [el("header", {}, [el("code", { text: tool })])]))
      : [el("p", { class: "hint", text: manifest ? manifest.text || UNMEASURED : UNMEASURED })]));
  };

  window.renderManifest = () => {
    const pre = $("manifestJson");
    if (!pre) return;
    const content = state.view && state.view.content;
    pre.textContent = content ? JSON.stringify({ manifest: content.manifest, service: content.service }, null, 2) : "";
  };

  window.buildEvidencePack = () => {
    const view = state.view;
    return {
      generated_at: new Date().toISOString(), repository: repo, issue: view && view.issue ? view.issue : { number: state.selected },
      read_at: view ? iso(view.readAt || view.at) : "", summary: view ? view.summary || view.problemText || "" : "",
      stages: ((view && view.stages) || []).map((s) => ({
        id: s.id, label: s.label, state: s.state, state_label: s.stateLabel, detail: s.detail, actor: s.actor, at: s.when,
        evidence: s.evidence.map((item) => item.url),
      })),
      review: (view && view.review) || null, content: (view && view.content) || null,
      compliance_checks: UNMEASURED,
    };
  };

  // ---- what the replaced functions do not reach -----------------------------------------------------------

  function chromeOnce() {
    document.head.append(el("style", { text:
      // The command palette and the explain drawer only know the sample runs and their written explanations.
      ".stage-pill.fail{border-color:var(--fail);background:#fef2f2}.stage-pill a{color:inherit}"
      + ".btn-explain,.compare-bar,#commandPalette,#fileDrop{display:none!important}"
      + ".rail-link{display:block;margin:12px 0 0;color:inherit;font-size:12px}" }));
    const text = (selector, value) => document.querySelectorAll(selector).forEach((node) => { node.textContent = value; });
    const hide = (selector) => document.querySelectorAll(selector).forEach((node) => { node.hidden = true; });
    text('#viewNav [data-view="operations"]', "Deployed apps");
    hide('[data-view-panel="factory-hub"] > .hint');
    hide("#intakeEntryHint");
    const pillars = document.querySelectorAll(".pillar-card > p:not(.hint)");
    if (pillars[1]) pillars[1].textContent = "See a request move through plan, build, checks, CI, and release.";
    if (pillars[2]) pillars[2].textContent = "Dev and production release checks of the selected request.";
    const form = $("intakeEntryLink");
    if (form) form.setAttribute("href", "/");
    text(".ops-panel > h3", "Operations · releases of the selected request");
    text("#opsSampleNote", `release workflow jobs · ${ACTIONS}`);
    text('[data-view-panel="compliance"] > .hint', UNMEASURED);
    text('[data-view-panel="evidence"] > .hint', "GitHub");
    text("#capabilitiesPanel > h3", "Selected government capabilities (this request)");
    text("#capabilitiesSampleNote", "");
    text(".meter-head", "This run · compliance checks");
    text(".meter-unit", `/9 · ${UNMEASURED}`);
    document.querySelectorAll('[data-view-panel="overview"] .grid-2 > div').forEach((node, index) => { if (index === 1) node.hidden = true; });
    const rail = $("appRail");
    if (rail) rail.append(el("a", { class: "rail-link", href: "/demo/", text: "Recorded demo" }));
  }

  function globalNote() {
    const view = state.view;
    const parts = [];
    if (state.listProblem) parts.push(state.listProblem);
    if (view && view.problem) parts.push(view.problemText);
    else if (view && view.rateLimit) {
      parts.push("GitHub's limit for reads without sign-in has been reached."
        + (view.rateLimit.resetAt ? ` After ${clock(view.rateLimit.resetAt)} it is read from GitHub directly again.` : "")
        + (view.stages.length && view.readAt ? ` Showing what was read at ${clock(view.readAt)}.` : ""));
    } else if (view && view.errors.length) {
      parts.push(`Some of it could not be read (${[...new Set(view.errors.map((e) => `${e.label}: ${F.failureText(e)}`))].join("; ")}).`);
    } else if (view) parts.push(`GitHub · ${clock(view.at)}`);
    else if (state.selected) parts.push("Loading from GitHub.");
    return parts.join(" ");
  }

  function decorate() {
    const view = state.view;
    const meta = $("meta");
    if (meta) {
      const issue = view && view.issue;
      meta.textContent = issue ? `#${issue.number} ${issue.title} · ${issue.user} · ${issue.state}`
        : state.selected ? `Issue #${state.selected}` : !state.listed ? "Loading from GitHub."
          : state.listProblem || "No target:app Issue yet.";
    }
    const note = $("demoDataNote");
    if (note) {
      note.replaceChildren(document.createTextNode(`${globalNote()} `),
        state.selected ? el("a", { href: `${F.DETAIL_PATH}?issue=${state.selected}`, text: "evidence" }) : "");
    }
    document.querySelectorAll("#gateList .gate-status, #matrixBody .pill").forEach((node) => {
      if (node.textContent === "pending") node.textContent = UNMEASURED;
    });
    document.querySelectorAll("#matrixBody .legal a").forEach((node) => {
      if (F.english(node.textContent, "") === "") node.textContent = lawName(node.textContent);
    });
    const manifest = view && view.content ? view.content.manifest : null;
    const hint = document.querySelector('[data-view-panel="manifest"] > .hint');
    if (hint) hint.replaceChildren(manifest && manifest.source ? external(manifest.source) : document.createTextNode(manifest ? manifest.text || "" : ""));
    const picks = document.querySelector("#capabilitiesRun > p.hint");
    const spec = view && view.content ? view.content.spec : null;
    if (picks) picks.textContent = spec && spec.state === "recorded" ? "The spec records no selected capabilities" : "";
    window.renderOperations(); // dashboard-app.js draws this table once at start, before anything is read
    const pct = $("meterPct");
    if (pct) pct.textContent = "—";
    // The board opens on the newest fact, not on the first step of a replay.
    if (state.booted && pipelineController && pipelineController.goToIndex) pipelineController.goToIndex(Number.MAX_SAFE_INTEGER, true);
  }

  // ---- reading -------------------------------------------------------------------------------------------

  async function loadList() {
    const key = `factory-dashboard:2:${repo}:list`;
    const cached = load(key);
    const stored = cached && Number.isFinite(cached.at) && Array.isArray(cached.items) ? cached : null;
    const snapshot = (await published("index.json")).map((payload) => F.readSnapshotIndex(payload, repo))
      .filter(Boolean).sort((x, y) => y.at - x.at)[0] || null;
    const fresh = (source, minutes) => Boolean(source) && Date.now() - source.at < minutes * 60 * 1000;
    const source = fresh(snapshot, 10) ? snapshot : fresh(stored, 5) ? stored : null;
    let merged = mergeList(state.items, source && source.items, null, "");
    if (!source) {
      const tracker = F.createTracker({
        repo, operator, issue: 0, fetch: (url, init) => window.fetch(url, init), now: () => Date.now(), digest: F.digest,
        limitedUntil: Number(load(`factory-dashboard:1:${repo}:limit`)) || 0,
      });
      const result = await tracker.listRequests();
      if (result.data) save(key, { at: Date.now(), items: result.data });
      const older = [snapshot, stored].filter(Boolean).sort((x, y) => y.at - x.at)[0] || null;
      merged = mergeList(state.items, result.data, older && older.items, result.data ? "" : `The list could not be read from GitHub (${F.failureText(result.error)}).`
        + (older ? ` Showing the list as of ${clock(older.at)}.` : ""));
    }
    state.items = merged.items;
    state.listProblem = merged.problem;
    listFailures = merged.problem ? listFailures + 1 : 0;
    return Boolean(snapshot);
  }

  // While the page is shown the run list is read again, so a request filed meanwhile appears; the selection stays.
  function watchList() {
    window.clearTimeout(listTimer);
    listTimer = window.setTimeout(async () => {
      if (document.hidden) {
        listDue = true;
        return;
      }
      listDue = false;
      const snapshots = await loadList().catch(() => false);
      update();
      if (snapshots) loadOthers();
      watchList();
    }, listDelay(listFailures));
  }

  // Published snapshots cost no GitHub quota: they tell where the other requests stand. Asked for only where
  // a published list was found.
  async function loadOthers() {
    await Promise.all(state.items.map(async (item) => {
      const known = (await published(`issue-${item.number}.json`)).map((payload) => F.readSnapshot(payload, repo, item.number)).filter(Boolean);
      if (!known.length) return;
      const tracker = F.createTracker({ repo, operator, issue: item.number, fetch: () => Promise.reject(new Error("not read")), now: () => Date.now(), digest: F.digest, limitedUntil: Infinity });
      known.forEach((value) => tracker.seed(value));
      const view = F.derive(await tracker.collect(), { repo, operator, ciChildren: config.ciChildren });
      if (view.stages.length || view.problem === "cancelled") state.views.set(item.number, view);
    }));
    update();
  }

  function select(number, push) {
    generation += 1;
    window.clearTimeout(timer);
    state.selected = number;
    state.view = state.views.get(number) || null;
    if (push) window.history.replaceState(null, "", `${window.location.pathname}?issue=${number}`);
    update();
    const gen = generation;
    const key = `factory-dashboard:1:${repo}#${number}`;
    const limitKey = `factory-dashboard:1:${repo}:limit`;
    const tracker = F.createTracker({
      repo, operator, issue: number, fetch: (url, init) => window.fetch(url, init), now: () => Date.now(), digest: F.digest,
      known: load(key) || {}, limitedUntil: Number(load(limitKey)) || 0,
    });
    let failures = 0;
    const refresh = async () => {
      due = false;
      const snapshots = (await published(`issue-${number}.json`)).map((payload) => F.readSnapshot(payload, repo, number)).filter(Boolean);
      snapshots.forEach((known) => tracker.seed(known));
      const view = F.derive(await tracker.collect(), { repo, operator, ciChildren: config.ciChildren });
      if (gen !== generation) return;
      save(key, tracker.known);
      save(limitKey, view.limitedUntil);
      failures = view.errors.length ? failures + 1 : 0;
      state.view = view;
      if (view.stages.length || view.problem === "cancelled") state.views.set(number, view);
      update();
      if (view.final) return;
      timer = window.setTimeout(() => {
        if (document.hidden) due = true;
        else refresh();
      }, F.nextDelay(view, Date.now(), failures, snapshots.length > 0));
    };
    state.refresh = refresh;
    return refresh();
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && due && state.refresh) state.refresh();
    if (!document.hidden && listDue) {
      listFailures = 0;
      watchList();
    }
  });
  LOG_URLS.length = 0;
  chromeOnce();
  window.updateRunChrome();
  window.renderPromotion();
  decorate();
  const guard = $(GUARD);
  if (guard) guard.remove();
  const ready = loadList().catch(() => { state.listProblem = "The list could not be read from GitHub."; }).then((snapshots) => {
    state.listed = true;
    const wanted = F.parseIssueParam(window.location.search);
    const first = Number.isInteger(wanted) && wanted > 0 ? wanted : state.items.length ? state.items[0].number : 0;
    if (first) select(first, false);
    if (snapshots) loadOthers();
    watchList();
  });
})();
