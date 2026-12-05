/* Gov pack factory monitor — application logic (no build). */
const LOG_URLS = ["./sample-log.jsonl", "./runs/run_ward_office_live.jsonl"];
const GATE_ORDER = ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"];
const C = () => window.GovDemoCopy;
const PIPELINE = ["Plan", "Build", "Test", "Gate", "Repair", "Deploy"];
const RUNS = {
  run_ward_office_live: {
    label: "Ward-office procedures (live pipeline)",
    request: "gov/requests/ward-office-procedures.md",
    blurb: "Government checks and CI steps come from a local pipeline recording.",
    live: true,
  },
  run_ward_office_procedures: {
    label: "Ward-office procedures (synthetic fallback)",
    request: "intake example · ward-office procedures",
    blurb: "Hand-written timeline for demo fallback only.",
    live: false,
  },
  run_once_only_benefits: {
    label: "Once-only benefits",
    request: "gov/requests/once-only-benefits.md",
    blurb: "Reuse verified records across offices; residents may use a personal assistant.",
    live: false,
  },
  run_certificate_request: {
    label: "Certificate request",
    request: "gov/requests/certificate-request.md",
    blurb: "Different request file, same compliance pack.",
    live: false,
  },
  run_accountability_incidents: {
    label: "FY2027 policy incident",
    request: "gov/contracts/accountability-record.schema.json",
    blurb: "Synthetic FY2027 limit change and blocked public incident draft.",
    live: false,
  },
};

const SYNTHETIC_DATA_NOTE = "All metrics on this page are synthetic demo data.";
const LIVE_DATA_NOTE =
  "Timestamps and operations data come from a local pipeline recording. No city-hall app is deployed.";
const INCIDENT_BY_TASK = {
  task_f6_policy: "inc_f6_resolved",
  task_f7_leak: "inc_f7_leaky",
};
function seedExplain(taskId) {
  const t = C()?.tasks?.[taskId];
  return t ? { gate: t.check, title: t.name, summary: t.summary } : null;
}
const FIELDS = ["ts", "run_id", "task_id", "event", "actor", "status", "detail", "attempt", "gate"];

let allEvents = [];
let activeRunId = "run_ward_office_live";
let capabilityCatalog = null;
let runCapabilities = {};
let activeView = "factory-hub";
let pipelineController = null;
let operationsData = null;
let logFilter = "all";
let baseline = null;
let journeyData = null;
let manifestByRun = {};
let f5Violation = false;
let accountabilityIndex = null;
let accountabilityRecords = {};
let accountabilityPublished = {};
let explainAudience = "vendor_internal";
let explainCtx = null;
const DEMO_SOURCE_SHA = "3ef0531";
let compareRunsOn = false;
let pipelineOpen = false;
let droppedEvidenceFile = null;
const ACC_STATUS_ORDER = [
  "detected",
  "investigating",
  "fixing",
  "verifying",
  "resolved",
  "monitoring",
];

function runEvents() {
  return allEvents.filter((e) => e.run_id === activeRunId);
}

function parseLog(text) {
  const events = [];
  text.split("\n").forEach((line, i) => {
    if (!line.trim()) return;
    let event;
    try {
      event = JSON.parse(line);
    } catch {
      throw new Error(`Line ${i + 1} is not valid JSON`);
    }
    const missing = FIELDS.filter((f) => !(f in event));
    if (missing.length) throw new Error(`Line ${i + 1} missing ${missing.join(", ")}`);
    events.push(event);
  });
  return events.sort((a, b) => Date.parse(a.ts) - Date.parse(b.ts));
}

function eventExplainCtx(e) {
  if (!e) return null;
  return {
    runId: e.run_id,
    taskId: e.task_id,
    gate: e.gate || undefined,
    label: e.detail?.slice(0, 80),
    eventTs: e.ts,
  };
}

function renderOperations() {
  const grid = document.getElementById("operationsGrid");
  const incList = document.getElementById("operationsIncidents");
  const note = document.getElementById("opsSampleNote");
  if (!grid || !operationsData) return;
  if (note && operationsData.sample_note) note.textContent = operationsData.sample_note;
  grid.innerHTML = "";
  (operationsData.apps || []).forEach((app) => {
    const tr = document.createElement("tr");
    const healthCls = app.health === "healthy" ? "pass" : app.health === "degraded" ? "warn" : "fail";
  const rel = app.last_release_utc
      ? new Date(app.last_release_utc).toISOString().replace("T", " ").slice(0, 16) + " UTC"
      : "—";
    tr.innerHTML = `
      <td><strong>${app.name}</strong><br><span class="mono" style="font-size:11px;color:var(--muted)">${app.release_label || ""}</span></td>
      <td>${app.environment}</td>
      <td><span class="pill ${healthCls}">${app.health}</span></td>
      <td class="mono" style="font-size:12px">${rel}</td>
      <td>${app.checks_passing} / ${app.checks_total}</td>
      <td>${app.open_incidents}</td>
      <td>${app.uptime_30d || "—"}</td>`;
    grid.appendChild(tr);
  });
  if (incList) {
    incList.replaceChildren();
    (operationsData.recent_incidents || []).forEach((inc) => {
      const li = document.createElement("li");
      const app = (operationsData.apps || []).find((a) => a.id === inc.app_id);
      li.innerHTML = `<span class="pill pending">${inc.status}</span><div><strong>${inc.title}</strong>
        <p>${app?.name || inc.app_id} · opened ${inc.opened_utc?.replace("T", " ").replace("Z", " UTC")}</p></div>`;
      incList.appendChild(li);
    });
    if (!(operationsData.recent_incidents || []).length) {
      incList.innerHTML = "<li><span class=\"pill pass\">none</span><div><p>No open incidents in sample data.</p></div></li>";
    }
  }
}

function syncPipelineReplay() {
  if (!pipelineController) return;
  const evs = runEvents();
  if (pipelineController._defaultTz) {
    pipelineController.setTimezone(pipelineController._defaultTz);
    pipelineController._defaultTz = null;
  }
  pipelineController.setEvents(evs);
}

function runGateStates(events) {
  return GATE_ORDER.map((g) => {
    const { overall } = latestGateStatus(events, g);
    if (overall === "pass") return "pass";
    if (overall === "fail") return "fail";
    return "pending";
  });
}

function checksPassedCount(events) {
  return runGateStates(events).filter((s) => s === "pass").length;
}

function repairsInProgress(events) {
  return events.some((e, i) => {
    if (e.event !== "attempt_started" || !String(e.actor).startsWith("repair:")) return false;
    return !events.slice(i + 1).some(
      (x) => x.task_id === e.task_id && x.event === "attempt_finished" && x.attempt === e.attempt
    );
  });
}

function promotionState(events) {
  const passed = checksPassedCount(events);
  const total = GATE_ORDER.length;
  const states = runGateStates(events);
  const blockers = [];
  states.forEach((st, i) => {
    if (st === "fail") blockers.push(`${C().gateName(GATE_ORDER[i])} still failing`);
  });
  if (activeRunId === "run_accountability_incidents") {
    const f7fail = events.some((e) => e.task_id === "task_f7_leak" && e.event === "gate_result" && e.status === "fail");
    if (f7fail) blockers.push("Public incident report not cleared for release");
  }
  if (repairsInProgress(events)) blockers.push("Factory fix still running");
  const needsApproval = events.some(
    (e) => e.task_id === "task_f5_agent" && e.event === "gate_result" && e.gate === "G8" && e.status === "fail"
  );
  if (needsApproval) blockers.push("Citizen assistant submit needs human approval");
  const deployOk = events.some((e) => e.event === "deploy" && e.status === "ok");
  const ready = blockers.length === 0 && passed === total && deployOk;
  return {
    branch: C().FACTORY_BRANCH,
    passed,
    total,
    blocked: blockers.length > 0 || passed < total,
    ready,
    reason: blockers.length ? blockers.join("; ") : ready ? "All nine checks passed and release recorded (demo)." : "Checks still running (demo).",
  };
}

function factoryStageStatus(events) {
  const hasPlan = events.some((e) => e.event === "task_created");
  const building = events.some(
    (e, i) =>
      e.event === "attempt_started" &&
      !String(e.actor).startsWith("repair:") &&
      !events.slice(i + 1).some((x) => x.task_id === e.task_id && x.event === "attempt_finished")
  );
  const repairs = repairsInProgress(events);
  const hasGate = events.some((e) => e.event === "gate_result");
  const allPass = checksPassedCount(events) === GATE_ORDER.length;
  const spec = hasPlan ? (hasGate || building ? "done" : "active") : "wait";
  const develop = building || repairs ? "active" : hasPlan && !hasGate ? "done" : hasPlan ? "wait" : "wait";
  const review = allPass ? "done" : hasGate ? "active" : "wait";
  return { spec, develop, review };
}

function buildAttentionItems(events) {
  const items = [];
  GATE_ORDER.forEach((g) => {
    const { overall } = latestGateStatus(events, g);
    if (overall === "fail") {
      items.push([`Failed: ${C().gateName(g)}`, `gate-${g}`]);
    }
  });
  if (activeRunId === "run_accountability_incidents") {
    if (events.some((e) => e.task_id === "task_f7_leak" && e.event === "report_published" && e.status === "blocked")) {
      items.push(["Blocked: public incident draft", "explain-f7"]);
    }
  }
  if (repairsInProgress(events)) items.push(["Fix in progress", "view-logs-repair"]);
  if (
    events.some((e) => e.task_id === "task_f5_agent" && e.event === "gate_result" && e.gate === "G8" && e.status === "fail")
  ) {
    items.push(["Approval: confirm before submit", "seed-f5_agent"]);
  }
  return items;
}

function fixCommitLabel(record) {
  const c = record?.fix?.commit;
  if (!c || c === "n/a" || String(c).startsWith("repair_")) return "demo: no real commit yet";
  return c;
}

function latestGateStatus(events, gate) {
  const byTask = new Map();
  for (const e of events) {
    if (e.event !== "gate_result" || e.gate !== gate) continue;
    byTask.set(e.task_id, e);
  }
  let sawFail = false;
  let sawPass = false;
  let overall = "none";
  for (const e of byTask.values()) {
    if (e.status === "fail") sawFail = true;
    if (e.status === "pass") sawPass = true;
  }
  for (const e of byTask.values()) {
    if (e.status === "fail") {
      overall = "fail";
      break;
    }
    if (e.status === "pass") overall = "pass";
  }
  return { overall, sawFail, sawPass };
}

function eventPhase(e) {
  if (e.event === "task_created") return "Plan";
  if (e.event === "deploy") return "Deploy";
  if (e.event === "gate_result") return "Gate";
  if (e.event === "attempt_started" && String(e.actor).startsWith("repair:")) return "Repair";
  if (e.event === "attempt_started") return "Build";
  if (e.event === "attempt_finished") return "Test";
  return "Build";
}

function updateRunChrome() {
  const run = RUNS[activeRunId];
  const live = run?.live === true;
  const note = document.getElementById("demoDataNote");
  if (note) note.textContent = live ? LIVE_DATA_NOTE : SYNTHETIC_DATA_NOTE;
  const sub = document.getElementById("railSub");
  if (sub) sub.textContent = live ? "compliance monitor · live pipeline" : "compliance monitor · synthetic";
  const developTitle = document.querySelector(".develop-panel > h3");
  if (developTitle) {
    developTitle.textContent = live ? "Work board · live ward-office run" : "Work board · sample timeline";
  }
}

function setActiveRun(runId) {
  if (!RUNS[runId] || !allEvents.some((e) => e.run_id === runId)) return;
  activeRunId = runId;
  document.querySelectorAll("[data-run-id]").forEach((el) => {
    el.classList.toggle("on", el.dataset.runId === runId);
  });
  render(allEvents);
}

function setView(view) {
  activeView = view;
  const focus = view === "develop" || view === "operations";
  document.body.classList.toggle("view-factory-focus", focus);
  document.querySelectorAll("#viewNav button").forEach((b) => {
    b.classList.toggle("on", b.dataset.view === view);
  });
  document.querySelectorAll("[data-view-panel]").forEach((p) => {
    p.hidden = p.dataset.viewPanel !== view;
  });
  if (view === "develop" || view === "operations") {
    window.MotionDashboard?._explain?.close?.();
  }
  const title = document.getElementById("pageTitle");
  const meta = document.getElementById("meta");
  if (title && view === "develop") title.textContent = "CivicWorks work board";
  else if (title && view === "operations") title.textContent = "Operations";
  else if (title) title.textContent = "CivicWorks compliance monitor";
  if (meta && focus) meta.textContent = RUNS[activeRunId]?.label || meta.textContent;
}

function setLogFilter(next) {
  logFilter = next;
  document.querySelectorAll("[data-log-filter]").forEach((b) => {
    b.classList.toggle("on", b.dataset.logFilter === next);
  });
  renderLogStream();
}

function mountRunList() {
  const root = document.getElementById("runList");
  root.innerHTML = "";
  [...new Set(allEvents.map((e) => e.run_id))]
    .filter((id) => RUNS[id])
    .forEach((id) => {
      const slice = allEvents.filter((e) => e.run_id === id);
      const fail = slice.some((e) => e.event === "gate_result" && e.status === "fail");
      const deploy = slice.some((e) => e.event === "deploy");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "run-card";
      btn.dataset.runId = id;
      btn.setAttribute("aria-pressed", id === activeRunId ? "true" : "false");
      btn.innerHTML = `<span class="run-dot ${deploy ? "ok" : fail ? "warn" : ""}"></span>
        <span class="run-txt"><strong>${RUNS[id].label}</strong>
        <small>${slice.length} events</small></span>`;
      btn.addEventListener("click", () => setActiveRun(id));
      root.appendChild(btn);
    });
}

function complianceStatus(events, gate) {
  if (!gate) return "manifest";
  const { overall, sawFail, sawPass } = latestGateStatus(events, gate);
  if (overall === "fail") return "fail";
  if (overall === "pass" && sawFail) return "repaired";
  if (overall === "pass") return "pass";
  return "pending";
}

function explainButton(ctx) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "btn-explain";
  b.textContent = "Explain";
  b.addEventListener("click", (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    openExplain(ctx);
  });
  return b;
}

function incidentMeta(id) {
  return accountabilityIndex?.incidents?.find((m) => m.id === id) || null;
}

function resolveIncidentId(ctx) {
  if (ctx.incidentId) return ctx.incidentId;
  if (ctx.taskId && INCIDENT_BY_TASK[ctx.taskId]) return INCIDENT_BY_TASK[ctx.taskId];
  if (ctx.gate === "G2" && ctx.runId === "run_accountability_incidents") return "inc_f6_resolved";
  if (ctx.gate === "G9") return "inc_f7_leaky";
  for (const [task, inc] of Object.entries(INCIDENT_BY_TASK)) {
    if (ctx.gate && allEvents.some((e) => e.task_id === task && e.gate === ctx.gate)) return inc;
  }
  return null;
}

function eventsForContext(ctx) {
  const run = ctx.runId || activeRunId;
  let evs = allEvents.filter((e) => e.run_id === run);
  if (ctx.taskId) evs = evs.filter((e) => e.task_id === ctx.taskId);
  else if (ctx.gate) evs = evs.filter((e) => e.gate === ctx.gate || (e.event === "gate_result" && e.gate === ctx.gate));
  if (ctx.eventTs) {
    const t = Date.parse(ctx.eventTs);
    evs = evs.filter((e) => Math.abs(Date.parse(e.ts) - t) < 60000);
  }
  return evs.sort((a, b) => Date.parse(a.ts) - Date.parse(b.ts));
}

function buildCapabilityNarrative(ctx) {
  const cap = catalogCapabilities().find((c) => c.id === ctx.capabilityId);
  const check = cap?.checks?.find((c) => c.id === ctx.checkId);
  const st = runCapabilities[activeRunId]?.checks?.[ctx.checkId] || "pending";
  return {
    id: `cap_${ctx.capabilityId}_${ctx.checkId}`,
    title: ctx.label || (check ? `${cap.name}: ${check.name}` : "Capability check"),
    status: st === "fail" ? "fixing" : st === "pass" ? "resolved" : "monitoring",
    trigger: { type: "capability_check", source: "factory capability catalog", effective_date: "", legal_ref: "" },
    impact: { programs: ["synthetic"], citizen_harm: st === "fail" ? "wrong_decision" : "none", affected_cases_count: 0 },
    timeline: [
      {
        at: new Date().toISOString(),
        actor: { type: "agent", id: "factory" },
        action: check?.summary || "Sample capability check from demo run data.",
        evidence_ref: "run-capabilities.json",
      },
    ],
    root_cause: st === "fail" ? "Sample failure injected for judges (not production)." : "",
    fix: { commit: DEMO_SOURCE_SHA, rules_changed: [], tests_added: [] },
    findings: [check?.summary, cap?.summary].filter(Boolean),
    verification: { gates: [], regression_cases_rerun: 0, rerun_mismatches: 0 },
    remediation: { cases_to_reprocess: 0, notices_required: false, appeal_rights_notice: false },
    improvement: "This drawer explains a per-capability automatic check on a synthetic CivicWorks run.",
    classification: "vendor_internal",
  };
}

function buildLogNarrative(ctx) {
  if (ctx.capabilityId && ctx.checkId) return buildCapabilityNarrative(ctx);
  const taskId =
    ctx.taskId ||
    Object.keys(C()?.tasks || {}).find((t) => {
      const info = C().tasks[t];
      return ctx.gate && info?.check === ctx.gate;
    });
  const seed = taskId ? seedExplain(taskId) : null;
  const evs = taskId ? allEvents.filter((e) => e.task_id === taskId) : eventsForContext(ctx);
  const fail = [...evs].reverse().find((e) => e.event === "gate_result" && e.status === "fail");
  const pass = fail
    ? evs.find((e) => e.event === "gate_result" && e.gate === fail.gate && e.status === "pass" && Date.parse(e.ts) > Date.parse(fail.ts))
    : null;
  const repairs = evs.filter((e) => String(e.actor).startsWith("repair:"));
  const status = pass ? "resolved" : fail ? "fixing" : "monitoring";
  const title =
    seed?.title || ctx.label || (fail ? `${C().gateName(fail.gate)} failure` : "Factory run note");
  const timeline = evs
    .filter((e) => ["gate_result", "attempt_started", "attempt_finished", "incident_status"].includes(e.event))
  .map((e) => ({
      at: e.ts,
      actor: { type: String(e.actor).startsWith("repair:") ? "agent" : e.actor.startsWith("vendor:") ? "vendor_staff" : "agent", id: e.actor },
      action: C().stripCodes(e.detail),
      evidence_ref: e.gate ? `log:gate:${e.gate}` : "log:event",
    }));
  return {
    id: `log_${taskId || ctx.gate || "ctx"}`,
    title,
    status,
    trigger: { type: seed ? "bug" : "policy_change", source: "CivicWorks monitor", effective_date: (fail || evs[0])?.ts?.slice(0, 10) || "", legal_ref: ctx.requirementId || "" },
    impact: { programs: ["synthetic"], citizen_harm: fail ? "wrong_decision" : "none", affected_cases_count: 0 },
    timeline: timeline.length ? timeline : [{ at: evs[0]?.ts || new Date().toISOString(), actor: { type: "agent", id: "factory" }, action: "No structured incident record for this slice.", evidence_ref: "log" }],
    root_cause: fail ? C().stripCodes(fail.detail) : "See linked log lines.",
    fix: { commit: repairs.length ? DEMO_SOURCE_SHA : "n/a", rules_changed: [], tests_added: [] },
    findings: fail
      ? [C().stripCodes(fail.detail), seed?.summary].filter(Boolean)
      : seed?.summary
        ? [seed.summary]
        : [],
    verification: {
      gates: fail ? [{ gate: fail.gate, status: pass ? "pass" : "fail" }] : [],
      regression_cases_rerun: pass ? 1 : 0,
      rerun_mismatches: 0,
    },
    remediation: { cases_to_reprocess: 0, notices_required: false, appeal_rights_notice: false },
    improvement: pass
      ? `${C().gateName(fail?.gate)} failed once, then passed after repair.`
      : "Open structured logs for full event text.",
    classification: "vendor_internal",
  };
}

function publicBlocked(record) {
  if (explainAudience !== "public") return false;
  const meta = incidentMeta(record?.id);
  if (meta?.public_blocked || meta?.g9_public_ok === false) return true;
  return record.g9_public_publish_blocked === true;
}

function formatLegalRef(ref) {
  if (!ref) return "—";
  if (typeof ref === "string") return ref;
  if (typeof ref === "object") return ref.name || ref.url || "";
  return String(ref);
}

async function maskedRecord(record) {
  if (explainAudience === "vendor_internal") return record;
  const key = `${record.id}:${explainAudience}`;
  if (accountabilityPublished[key]) return accountabilityPublished[key];
  if (window.AccountabilityRedact?.redactRecord) {
    return window.AccountabilityRedact.redactRecord(record, explainAudience);
  }
  return record;
}

function exportSafeView(view) {
  const out = JSON.parse(JSON.stringify(view));
  if (out.verification?.gates) {
    out.verification.gates = out.verification.gates.map((g) => ({
      check: C().gateName(g.gate),
      status: g.status,
      trace: g.gate,
    }));
  }
  return out;
}

function exportExplain(kind, view) {
  const safe = exportSafeView(view);
  const base = `${view.id}_${explainAudience}`;
  if (kind === "json") {
    const blob = new Blob([JSON.stringify(safe, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${base}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
    return;
  }
  const html = `<!doctype html><html lang="en"><head><meta charset=utf-8><title>${view.title}</title>
<style>body{font-family:system-ui,sans-serif;max-width:720px;margin:2rem auto;line-height:1.5}
h1{font-size:1.25rem}.meta{color:#666;font-size:.85rem}pre{background:#f4f4f5;padding:12px;font-size:11px}</style></head><body>
<h1>${view.title}</h1>
<p class="meta">Audience ${explainAudience} · synthetic demo data · record ${view.id}</p>
<p><strong>Status:</strong> ${view.status}</p>
<p><strong>Trigger:</strong> ${view.trigger?.type} · ${formatLegalRef(view.trigger?.legal_ref)}</p>
<p><strong>Improvement:</strong> ${view.improvement || ""}</p>
<pre>${JSON.stringify(safe, null, 2)}</pre>
</body></html>`;
  const blob = new Blob([html], { type: "text/html" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${base}.html`;
  a.click();
  URL.revokeObjectURL(a.href);
}

function actorLabel(actor) {
  const t = actor?.type || "agent";
  const labels = { agent: "Agent", vendor_staff: "Vendor", agency_staff: "Agency" };
  return `${labels[t] || t} · ${actor?.id || ""}`;
}

async function renderExplainPanel() {
  const body = document.getElementById("explainBody");
  const titleEl = document.getElementById("explainTitle");
  if (!body || !explainCtx) return;

  const incId = resolveIncidentId(explainCtx);
  let record = incId ? accountabilityRecords[incId] : null;
  if (!record) record = buildLogNarrative(explainCtx);
  titleEl.textContent = record.title || "What happened";

  if (publicBlocked(record)) {
    body.innerHTML = `<div class="explain-blocked" id="explainPublicBlocked">
      <strong>Public export blocked.</strong> The public incident report review has not passed yet. Use Vendor internal or Agency view, or fix the published draft.
    </div>`;
    return;
  }

  const view = await maskedRecord(record);
  const stIdx = ACC_STATUS_ORDER.indexOf(record.status);
  const stepper = ACC_STATUS_ORDER.map((s, i) => {
    const cls = s === record.status ? "on" : i < stIdx ? "done" : "";
    return `<span class="explain-step ${cls}">${s}</span>`;
  }).join("");
  const timeline = (view.timeline || [])
    .map((t) => `<li><time class="mono">${C().formatLogTime(t.at)}</time> ${actorLabel(t.actor)}: ${C().stripCodes(t.action)}</li>`)
    .join("");
  const gates = (view.verification?.gates || [])
    .map(
      (g) =>
        `<span class="pill ${g.status === "pass" ? "pass" : "fail"}" data-gate="${g.gate}">${C().gateName(g.gate)} ${g.status}</span>`
    )
    .join(" ");
  const findings = (view.findings || record.findings || [])
    .concat(view.root_cause ? [view.root_cause] : [])
    .filter(Boolean)
    .map((f) => `<li>${C().stripCodes(f)}</li>`)
    .join("");
  const dropArt = droppedEvidenceFile
    ? `<span class="pill ok">Attached: ${droppedEvidenceFile}</span>`
    : "";
  const logLines = eventsForContext(explainCtx)
    .slice(-6)
    .map((e) => `${C().formatLogTime(e.ts)} · ${C().logSummary(e)}`)
    .join("\n");
  const commitNote = fixCommitLabel(view);

  body.innerHTML = `
    <p class="hint">Synthetic demo · audience: ${explainAudience.replace(/_/g, " ")}</p>
    <div class="explain-stepper">${stepper}</div>
    <h4 style="font-size:12px;margin:12px 0 6px">What the check found</h4>
    <ul class="explain-findings">${findings || "<li>No single-line finding in this slice (demo).</li>"}</ul>
    <h4 style="font-size:12px;margin:12px 0 6px">Artifacts</h4>
    <div class="explain-artifacts">
      <button type="button" id="explainExportJson">Finding summary (JSON)</button>
      <button type="button" id="explainExportHtml">Printable export</button>
      <button type="button" id="explainRulesDiff">Rules file diff (demo)</button>
      ${dropArt}
    </div>
    <dl class="explain-dl">
      <dt>Trigger</dt><dd>${view.trigger?.type || "—"} · ${formatLegalRef(view.trigger?.legal_ref) || "—"}</dd>
      <dt>Fix status</dt><dd>${commitNote}</dd>
    </dl>
    <h4 style="font-size:12px;margin:14px 0 6px">Actions taken</h4>
    <ol class="explain-timeline">${timeline}</ol>
    <h4 style="font-size:12px;margin:14px 0 6px">Verification</h4>
    <p>${gates || "—"}</p>
    <p class="hint">Follow-up: ${view.improvement || "—"}</p>
    <pre class="explain-evidence" aria-label="Linked log excerpt">${logLines || "No log lines in this slice."}</pre>
    <details class="tech-details">
      <summary>Technical details (internal ids)</summary>
      <p class="mono">Record ${view.id}</p>
      <p class="mono">Demo pack ref ${DEMO_SOURCE_SHA}</p>
    </details>
    <div class="explain-export">
      <button type="button" id="explainJumpLogs">Open in logs</button>
    </div>`;

  document.getElementById("explainExportJson")?.addEventListener("click", () => exportExplain("json", view));
  document.getElementById("explainExportHtml")?.addEventListener("click", () => exportExplain("html", view));
  document.getElementById("explainRulesDiff")?.addEventListener("click", () => {
    const diff = {
      demo: true,
      file: "gov/rules/snap_fy2026.yaml",
      note: "Synthetic diff preview for judges (not a live patch).",
    };
    const blob = new Blob([JSON.stringify(diff, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "rules-diff-demo.json";
    a.click();
    URL.revokeObjectURL(a.href);
  });
  document.getElementById("explainJumpLogs")?.addEventListener("click", () => {
    setView("logs");
    if (explainCtx.gate) setLogFilter("gates");
    highlightLog({ taskId: explainCtx.taskId, gate: explainCtx.gate });
    window.MotionDashboard?._explain?.close();
  });
}

function openExplain(ctx) {
  explainCtx = { ...ctx };
  if (ctx.runId) setActiveRun(ctx.runId);
  renderExplainPanel();
  window.MotionDashboard?._explain?.open(document.activeElement);
}

function capabilityStatusLabel(status) {
  if (status === "pass") return "passed";
  if (status === "fail") return "failed";
  if (status === "pending") return "pending";
  return "not run";
}

function catalogCapabilities() {
  return capabilityCatalog?.capabilities || [];
}

function renderCapabilitiesRun() {
  const root = document.getElementById("capabilitiesRun");
  const note = document.getElementById("capabilitiesSampleNote");
  if (!root) return;
  const runMeta = runCapabilities[activeRunId];
  const ids = runMeta?.capability_ids || [];
  if (note && runMeta?.sample_note) note.textContent = runMeta.sample_note;
  if (!ids.length) {
    root.innerHTML = "<p class=\"hint\">No capability picks recorded for this sample run.</p>";
    return;
  }
  const index = Object.fromEntries(catalogCapabilities().map((c) => [c.id, c]));
  root.innerHTML = "";
  ids.forEach((capId) => {
    const cap = index[capId];
    const card = document.createElement("article");
    card.className = "cap-run-card";
    const st = cap?.status;
    const statusNote =
      st === "mock" ? "Mocked in demo" : st === "planned" ? "Planned capability" : st === "ready" ? "Ready hook" : "";
    card.innerHTML = `<h4>${cap?.name || "Capability"}</h4>
      <p class="cap-run-sum">${cap?.summary || ""}${statusNote ? ` <span class="pill pending">${statusNote}</span>` : ""}</p>`;
    (cap?.checks || []).forEach((ch) => {
      const stKey = runMeta.checks?.[ch.id] || "pending";
      const row = document.createElement("div");
      row.className = "cap-check-row";
      const pill = document.createElement("span");
      pill.className = `pill ${stKey === "pass" ? "pass" : stKey === "fail" ? "fail" : "pending"}`;
      pill.textContent = capabilityStatusLabel(stKey);
      const text = document.createElement("p");
      text.textContent = ch.summary || ch.name || "Check";
      row.appendChild(pill);
      row.appendChild(text);
      if (stKey === "fail" || stKey === "pass") {
        row.appendChild(
          explainButton({
            runId: activeRunId,
            capabilityId: capId,
            checkId: ch.id,
            label: `${cap?.name || "Capability"}: ${ch.name}`,
          })
        );
      }
      card.appendChild(row);
    });
    root.appendChild(card);
  });
}

function buildPaletteExtras() {
  const out = [];
  const runMeta = runCapabilities[activeRunId];
  if (runMeta?.capability_ids?.length) {
    const index = Object.fromEntries(catalogCapabilities().map((c) => [c.id, c]));
    runMeta.capability_ids.forEach((capId) => {
      const cap = index[capId];
      (cap?.checks || []).forEach((ch) => {
        out.push([`Explain: ${cap?.name || "cap"} — ${ch.name}`, `explain-cap-${capId}-${ch.id}`, ""]);
      });
    });
  }
  if (!accountabilityIndex) return out;
  accountabilityIndex.incidents.forEach((m) => {
    const rec = accountabilityRecords[m.id];
    const label = m.palette_label || `Explain: ${rec?.title?.slice(0, 52) || "incident"}`;
    out.push([label, `explain-inc-${m.id}`, ""]);
    (m.keywords || []).forEach((kw) => {
      out.push([kw, `explain-inc-${m.id}`, ""]);
    });
  });
  Object.values(RUNS).forEach((r) => {
    out.push([`Explain run: ${r.label}`, `explain-run-${r.label}`, ""]);
  });
  return out;
}

function renderCompliance(events) {
  if (!baseline) return;
  const tbody = document.getElementById("matrixBody");
  tbody.innerHTML = "";
  baseline.requirements.forEach((req) => {
    const st = complianceStatus(events, req.gate);
    const gate = req.gate || "—";
    const ref = req.legal_refs[0];
    const tr = document.createElement("tr");
    tr.dataset.reqId = req.id;
    tr.innerHTML = `
      <td>${req.title}</td>
      <td class="legal"><a href="${ref.url}" target="_blank" rel="noopener">${ref.name}</a>${
      ref.unverified ? ' <span class="tag">unverified link (demo)</span>' : ""
    }</td>
      <td>${gate === "—" ? "App settings review" : C().gateName(gate)}</td>
      <td><span class="pill ${st}">${st}</span></td>
      <td class="ev-cell"><a href="#view-logs" data-goto-logs="${gate}">View log</a></td>`;
    tbody.appendChild(tr);
    const evCell = tr.querySelector(".ev-cell");
    if (req.gate) {
      evCell.appendChild(explainButton({ gate: req.gate, requirementId: req.id, runId: activeRunId }));
    }
  });
  tbody.querySelectorAll("[data-goto-logs]").forEach((a) => {
    a.addEventListener("click", (ev) => {
      ev.preventDefault();
      setView("logs");
      const g = a.dataset.gotoLogs;
      if (g !== "—") setLogFilter("gates");
      highlightLog({ gate: g !== "—" ? g : null });
    });
  });
}

function renderJourney() {
  const root = document.getElementById("journeyMap");
  const j = journeyData?.[activeRunId];
  if (!j) {
    root.textContent = "No journey data for this run.";
    return;
  }
  root.innerHTML = `<p class="hint">${j.title}</p><div class="journey-lane" id="journeyLane"></div>`;
  const lane = document.getElementById("journeyLane");
  j.offices.forEach((o, i) => {
    const node = document.createElement("div");
    node.className = "j-node";
    node.innerHTML = `<span class="j-kind">${o.kind}</span><strong>${o.label}</strong>`;
    lane.appendChild(node);
    if (i < j.offices.length - 1) {
      const arr = document.createElement("div");
      arr.className = "j-arrow";
      arr.textContent = "→";
      lane.appendChild(arr);
    }
  });
  const flows = document.createElement("ul");
  flows.className = "j-flows";
  j.flows.forEach((f) => {
    const li = document.createElement("li");
    li.innerHTML = `<code>${f.field}</code> · ${f.from} → ${f.to} · consent <span class="mono">${f.consent}</span> · freshness ${f.freshness_days}d`;
    flows.appendChild(li);
  });
  root.appendChild(flows);
  const breaks = document.createElement("div");
  breaks.className = "j-breaks";
  Object.entries(j.seed_breaks || {}).forEach(([seed, b]) => {
    const el = document.createElement("p");
    el.className = "j-break";
    const taskId = C()?.seedKeys?.[seed];
    const checkName = b.gate ? C().gateName(b.gate) : "check";
    el.innerHTML = `<strong>${C()?.tasks?.[taskId]?.name || seed}</strong> · ${checkName}. ${C().stripCodes(b.note)}`;
    el.appendChild(explainButton({ gate: b.gate, taskId, runId: activeRunId }));
    breaks.appendChild(el);
  });
  if (!Object.keys(j.seed_breaks || {}).length) {
    breaks.innerHTML = `<p class="hint">No seeded cross-procedure breaks on this request.</p>`;
  }
  root.appendChild(breaks);
}

function renderConsentMcp(events) {
  const m = manifestByRun[activeRunId];
  const ledger = document.getElementById("consentLedger");
  const tools = document.getElementById("mcpTools");
  if (!m) {
    ledger.textContent = "Manifest not loaded.";
    tools.textContent = "";
    return;
  }
  ledger.innerHTML = `<table class="mini"><thead><tr><th>Consent</th><th>Purpose</th><th>Fields</th><th>Scope</th></tr></thead><tbody></tbody></table>`;
  const tb = ledger.querySelector("tbody");
  m.consents.forEach((c) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td class="mono">${c.id}</td><td>${c.purpose}</td><td class="mono">${c.fields.join(", ")}</td><td class="mono">${c.scope}</td>`;
    tb.appendChild(tr);
  });
  f5Violation = events.some(
    (e) => e.task_id === "task_f5_agent" && e.event === "gate_result" && e.gate === "G8" && e.status === "fail"
  );
  tools.innerHTML = "";
  (m.agent_interface?.tools || []).forEach((t) => {
    let violation = false;
    let confirm = t.requires_human_confirmation;
    if (f5Violation && t.writes && t.name.includes("submit")) {
      violation = true;
      confirm = false;
    }
    const card = document.createElement("article");
    card.className = "mcp-card" + (violation ? " violation" : "");
    card.innerHTML = `
      <header><code>${t.name}</code>${violation ? '<span class="pill fail">Missing human confirmation</span>' : ""}</header>
      <dl>
        <dt>Allowed actions</dt><dd class="mono">${t.scopes.join(", ")}</dd>
        <dt>Can change records</dt><dd>${t.writes ? "Yes" : "No"}</dd>
        <dt>Needs human click first</dt><dd class="${confirm ? "ok" : "bad"}">${confirm ? "Yes" : "No"}</dd>
        <dt>Who may use it</dt><dd class="mono">${t.delegation}</dd>
      </dl>`;
    if (violation) card.querySelector("header")?.appendChild(explainButton({ taskId: "task_f5_agent", gate: "G8", runId: activeRunId }));
    tools.appendChild(card);
  });
}

function renderManifest() {
  const pre = document.getElementById("manifestJson");
  const m = manifestByRun[activeRunId];
  pre.textContent = m ? JSON.stringify(m, null, 2) : "{}";
}

function buildEvidencePack(events) {
  const rows = baseline.requirements.map((req) => ({
    id: req.id,
    title: req.title,
    gate: req.gate,
    legal_refs: req.legal_refs,
    status: complianceStatus(events, req.gate),
  }));
  const gates = GATE_ORDER.map((g) => ({
    gate: g,
    label: C().gateName(g),
    summary: C().gates[g].summary,
    ...latestGateStatus(events, g),
  }));
  return {
    generated_at: new Date().toISOString(),
    run_id: activeRunId,
    request: RUNS[activeRunId]?.request,
    app_manifest: manifestByRun[activeRunId]?.app_name,
    profile_id: baseline.profile_id,
    compliance_rows: rows,
    gate_summary: gates,
    synthetic_only: true,
    note: "Audit-ready summary for state procurement / ATO review (demo).",
  };
}

function renderEvidence(events) {
  const box = document.getElementById("evidencePreview");
  box.textContent = JSON.stringify(buildEvidencePack(events), null, 2);
}

function downloadEvidence() {
  const pack = buildEvidencePack(runEvents());
  const blob = new Blob([JSON.stringify(pack, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `gov-evidence-${activeRunId}.json`;
  a.click();
  URL.revokeObjectURL(a.href);
}

function taskState(events, taskId) {
  const ev = events.filter((e) => e.task_id === taskId);
  if (ev.some((e) => e.event === "deploy")) return "done";
  const fails = ev.filter((e) => e.event === "gate_result" && e.status === "fail");
  const passes = ev.filter((e) => e.event === "gate_result" && e.status === "pass");
  const openRepair = ev.some(
    (e) => e.event === "attempt_started" && String(e.actor).startsWith("repair:") && !ev.some(
      (x) => x.event === "attempt_finished" && x.attempt === e.attempt && Date.parse(x.ts) > Date.parse(e.ts)
    )
  );
  if (openRepair) return "repair";
  for (const f of fails) {
    const fixed = passes.some(
      (p) => p.gate === f.gate && Date.parse(p.ts) > Date.parse(f.ts)
    );
    if (!fixed) return "blocked";
  }
  const started = ev.filter((e) => e.event === "attempt_started");
  const finished = ev.filter((e) => e.event === "attempt_finished");
  if (started.length > finished.length) return "running";
  if (ev.some((e) => e.event === "task_created")) return "queued";
  return "ready";
}

function renderTaskBoard(events) {
  const cols = { queued: [], running: [], blocked: [], repair: [], done: [] };
  const tasks = [...new Set(events.map((e) => e.task_id))];
  tasks.forEach((t) => {
    const st = taskState(events, t);
    const card = document.createElement("article");
    card.className = "task-card";
    card.innerHTML = `<span>${C().taskName(t)}</span><span class="pill ${st}">${st}</span>`;
    card.dataset.taskId = t;
    if (st === "blocked" || st === "repair" || st === "done") {
      card.appendChild(explainButton({ taskId: t, runId: activeRunId }));
    }
    const colKey = cols[st] ? st : "queued";
    cols[colKey].push(card);
  });
  Object.entries(cols).forEach(([key, cards]) => {
    const root = document.querySelector(`[data-task-col="${key}"]`);
    if (!root) return;
    root.innerHTML = "";
    cards.forEach((c) => root.appendChild(c));
  });
}

function renderPipelineActivity(events) {
  const root = document.getElementById("activityFeed");
  root.innerHTML = "";
  PIPELINE.forEach((phase) => {
    const col = document.createElement("section");
    col.className = "act-col";
    col.innerHTML = `<h3>${phase}</h3><ul></ul>`;
    const ul = col.querySelector("ul");
    events
      .filter((e) => eventPhase(e) === phase)
      .slice(-6)
      .forEach((e) => {
        const li = document.createElement("li");
        li.innerHTML = `<time class="mono">${e.ts.slice(11, 19)}</time> <span>${C().taskName(e.task_id)}</span> <em>${C().humanizeLogEvent(e).slice(0, 72)}…</em>`;
        if (e.event === "gate_result" && e.status === "fail") {
          li.appendChild(explainButton({ taskId: e.task_id, gate: e.gate, runId: activeRunId, eventTs: e.ts }));
        }
        ul.appendChild(li);
      });
    root.appendChild(col);
  });
}

function renderLogStream() {
  const stream = document.getElementById("logStream");
  if (!stream) return;
  stream.innerHTML = "";
  runEvents()
    .filter((e) => {
      if (logFilter === "gates") return e.event === "gate_result";
      if (logFilter === "deploy") return e.event === "deploy";
      if (logFilter === "repair") return String(e.actor).startsWith("repair:");
      return true;
    })
    .forEach((e) => {
      const tr = document.createElement("tr");
      tr.className = e.status === "fail" ? "fail" : e.status === "pass" ? "pass" : "";
      tr.dataset.task = e.task_id;
      tr.dataset.gate = e.gate || "";
      const tdTime = document.createElement("td");
      tdTime.className = "col-time";
      tdTime.textContent = C().formatLogTime(e.ts);
      const tdTask = document.createElement("td");
      tdTask.className = "col-task";
      tdTask.textContent = C().taskName(e.task_id);
      const tdSum = document.createElement("td");
      tdSum.className = "col-summary";
      tdSum.textContent = C().logSummary(e);
      const tdActor = document.createElement("td");
      tdActor.className = "col-actor";
      tdActor.textContent = C().actorDisplay(e.actor);
      tr.append(tdTime, tdTask, tdSum, tdActor);
      if (e.status === "fail" || e.event === "incident_opened" || e.event === "incident_status") {
        tdSum.appendChild(explainButton({ taskId: e.task_id, gate: e.gate || undefined, runId: e.run_id, eventTs: e.ts }));
      }
      stream.appendChild(tr);
    });
}

function highlightLog({ taskId, gate }) {
  document.querySelectorAll("#logStream tr").forEach((l) => l.classList.remove("hl"));
  for (const l of document.querySelectorAll("#logStream tr")) {
    if (taskId && l.dataset.task !== taskId) continue;
    if (gate && l.dataset.gate !== gate) continue;
    l.classList.add("hl");
    l.scrollIntoView({ block: "nearest" });
    break;
  }
}

function renderPromotion(events) {
  const p = promotionState(events);
  const branchEl = document.getElementById("promoBranch");
  const checksEl = document.getElementById("promoChecks");
  const stateEl = document.getElementById("promoState");
  const reasonEl = document.getElementById("promoReason");
  if (branchEl) branchEl.textContent = `Dev branch ${p.branch} · demo data`;
  if (checksEl) checksEl.textContent = `${p.passed}/${p.total} checks passed before merge to main`;
  if (stateEl) {
    stateEl.textContent = p.ready ? "Promotion ready (demo)" : "Promotion blocked (demo)";
    stateEl.className = "promo-state " + (p.ready ? "ready" : "blocked");
  }
  if (reasonEl) reasonEl.textContent = p.reason;
  if (window.MotionDashboard?.setFactoryState) {
    MotionDashboard.setFactoryState({
      ...p,
      gateStates: runGateStates(events),
      running: repairsInProgress(events) || events.some((e, i) =>
        e.event === "attempt_started" && !events.slice(i + 1).some((x) => x.task_id === e.task_id && x.event === "attempt_finished")
      ),
    });
  }
}

function renderFactoryStages(events) {
  const root = document.getElementById("factoryStages");
  if (!root) return;
  const st = factoryStageStatus(events);
  const phases = [
    ["Spec", "Read request and compliance profile", st.spec],
    ["Develop", "Workers build and wire the app", st.develop],
    ["Review", "Automated checks and fixes", st.review],
  ];
  root.innerHTML = phases
    .map(
      ([name, sub, status]) =>
        `<span class="stage-pill ${status}"><span><strong>${name}</strong><br><span class="st-label">${sub}</span></span><span>${status === "done" ? "Done" : status === "active" ? "In progress" : "Waiting"}</span></span>`
    )
    .join("");
}

function renderCompactTimeline(events) {
  const root = document.getElementById("compactTimeline");
  if (!root) return;
  root.innerHTML = "";
  const taskIds = [...new Set(events.map((e) => e.task_id))].filter((t) => C().tasks[t]?.check);
  taskIds.slice(0, 8).forEach((taskId) => {
    const evs = events.filter((e) => e.task_id === taskId);
    const fail = evs.find((e) => e.event === "gate_result" && e.status === "fail");
    const pass = fail
      ? evs.find((e) => e.event === "gate_result" && e.gate === fail.gate && e.status === "pass" && Date.parse(e.ts) > Date.parse(fail.ts))
      : evs.find((e) => e.event === "gate_result" && e.status === "pass");
    const li = document.createElement("li");
    const badges = [];
    if (fail) badges.push(`<span class="attempt-badge fail">Attempt ${fail.attempt || 1} failed</span>`);
    if (pass) badges.push(`<span class="attempt-badge pass">Attempt ${pass.attempt || 2} passed</span>`);
    li.innerHTML = `<strong>${C().taskName(taskId)}</strong> ${badges.join(" ")}`;
    if (fail) li.appendChild(explainButton({ taskId, gate: fail.gate, runId: activeRunId }));
    root.appendChild(li);
  });
}

function renderComparePanel() {
  const panel = document.getElementById("comparePanel");
  const toggle = document.getElementById("compareRunsToggle");
  if (!panel || !toggle) return;
  panel.hidden = !compareRunsOn;
  panel.classList.toggle("on", compareRunsOn);
  if (!compareRunsOn) {
    panel.innerHTML = "";
    return;
  }
  const runs = ["run_once_only_benefits", "run_certificate_request"];
  panel.innerHTML = runs
    .map((runId) => {
      const slice = allEvents.filter((e) => e.run_id === runId);
      const rows = GATE_ORDER.map((g) => {
        const { overall, sawFail } = latestGateStatus(slice, g);
        const label = overall === "pass" && sawFail ? "fixed" : overall;
        return `<li>${C().gateName(g)}: <span class="pill ${label === "pass" || label === "fixed" ? "pass" : label}">${label}</span></li>`;
      }).join("");
      return `<article class="compare-card"><h4>${RUNS[runId].label}</h4><ul class="j-flows">${rows}</ul></article>`;
    })
    .join("");
}

function handlePaletteCommand(cmd) {
  if (cmd === "view-factory-hub") setView("factory-hub");
  else if (cmd === "view-develop") setView("develop");
  else if (cmd === "view-operations") setView("operations");
  else if (cmd === "view-overview") setView("overview");
  else if (cmd === "view-compliance") setView("compliance");
  else if (cmd === "view-journey") setView("journey");
  else if (cmd === "view-agent") setView("agent");
  else if (cmd === "view-manifest") setView("manifest");
  else if (cmd === "view-evidence") setView("evidence");
  else if (cmd === "view-tasks") setView("tasks");
  else if (cmd === "view-logs") setView("logs");
  else if (cmd === "view-logs-repair") {
    setView("logs");
    setLogFilter("repair");
  }
  else if (cmd === "run-ward-office") setActiveRun("run_ward_office_live");
  else if (cmd.startsWith("explain-cap-")) {
    const rest = cmd.slice("explain-cap-".length);
    let cap = null;
    let checkId = "";
    for (const candidate of catalogCapabilities()) {
      const prefix = `${candidate.id}-`;
      if (rest.startsWith(prefix)) {
        cap = candidate;
        checkId = rest.slice(prefix.length);
        break;
      }
    }
    const check = cap?.checks?.find((c) => c.id === checkId);
    openExplain({
      runId: activeRunId,
      capabilityId: cap?.id,
      checkId,
      label: check && cap ? `${cap.name}: ${check.name}` : "Capability check",
    });
  } else if (cmd === "run-once-only") setActiveRun("run_once_only_benefits");
  else if (cmd === "run-certificate") setActiveRun("run_certificate_request");
  else if (cmd === "run-accountability") setActiveRun("run_accountability_incidents");
  else if (cmd.startsWith("seed-")) {
    openExplain({ taskId: cmd.replace("seed-", "task_"), runId: activeRunId });
  }   else if (cmd.startsWith("gate-")) {
    setView("logs");
    setLogFilter("gates");
    highlightLog({ gate: cmd.replace("gate-", "") });
  } else if (cmd === "explain-f6") {
    setActiveRun("run_accountability_incidents");
    openExplain({ incidentId: "inc_f6_resolved", taskId: "task_f6_policy", gate: "G2", runId: "run_accountability_incidents" });
  } else if (cmd === "explain-f7") {
    setActiveRun("run_accountability_incidents");
    openExplain({ incidentId: "inc_f7_leaky", taskId: "task_f7_leak", gate: "G9", runId: "run_accountability_incidents" });
  } else if (cmd.startsWith("explain-inc-")) {
    const id = cmd.replace("explain-inc-", "");
    const meta = accountabilityIndex?.incidents?.find((m) => m.id === id);
    if (id === "inc_f6_resolved") setActiveRun("run_accountability_incidents");
    openExplain({
      incidentId: id,
      taskId: id === "inc_f6_resolved" ? "task_f6_policy" : "task_f7_leak",
      runId: "run_accountability_incidents",
    });
  } else if (cmd.startsWith("explain-run-")) {
    const label = cmd.replace("explain-run-", "");
    const runId = Object.entries(RUNS).find(([, v]) => v.label === label)?.[0];
    if (runId) {
      setActiveRun(runId);
      openExplain({ runId, label });
    }
  }
}

function renderGates(events) {
  const root = document.getElementById("gateList");
  if (!root) return;
  root.innerHTML = "";
  GATE_ORDER.forEach((id) => {
    const { overall, sawFail } = latestGateStatus(events, id);
    const hadFail = events.some((e) => e.event === "gate_result" && e.gate === id && e.status === "fail");
    const mark = overall === "fail" ? "fail" : overall === "pass" ? "pass" : "";
    const statusText =
      overall === "pass" && sawFail
        ? "failed, then fixed"
        : overall === "pass"
          ? "passed"
          : overall === "fail"
            ? "failed"
            : "pending";
    const row = document.createElement("div");
    row.className = "gate-row";
    row.dataset.gate = id;
    const svg =
      mark === "fail"
        ? `<svg viewBox="0 0 24 24"><path d="M7 7l10 10M17 7 7 17"/></svg>`
        : `<svg viewBox="0 0 24 24"><path d="M6 12.5l4 4L18 8"/></svg>`;
    row.innerHTML = `
      <span class="stamp ${mark}">${svg}</span>
      <div class="gate-text">
        <strong class="gate-lab">${C().gateName(id)}</strong>
        <p class="gate-summary">${C().gates[id].summary}</p>
      </div>
      <span class="gate-status ${mark}">${statusText}</span>`;
    if (hadFail || sawFail || overall === "fail") {
      row.appendChild(explainButton({ gate: id, runId: activeRunId }));
    }
    root.appendChild(row);
  });
}

function render(events) {
  allEvents = events;
  mountRunList();
  if (!events.some((e) => e.run_id === activeRunId)) {
    activeRunId = [...new Set(events.map((e) => e.run_id))][0] || activeRunId;
  }
  document.querySelectorAll("[data-run-id]").forEach((el) => {
    const on = el.dataset.runId === activeRunId;
    el.classList.toggle("on", on);
    if (el.classList.contains("run-card")) el.setAttribute("aria-pressed", on ? "true" : "false");
  });
  const slice = runEvents();
  const meta = RUNS[activeRunId];
  document.getElementById("content").hidden = false;
  document.getElementById("meta").textContent = `${meta?.label || activeRunId} · ${meta?.blurb || ""}`;
  updateRunChrome();
  renderPromotion(slice);
  renderFactoryStages(slice);
  renderCompactTimeline(slice);
  renderCapabilitiesRun();
  syncPipelineReplay();
  window.MotionDashboard?._palette?.setExtras(buildPaletteExtras());
  renderComparePanel();
  if (pipelineOpen) renderPipelineActivity(slice);
  renderGates(slice);
  renderTaskBoard(slice);
  renderCompliance(slice);
  renderJourney();
  renderConsentMcp(slice);
  renderManifest();
  renderEvidence(slice);
  renderLogStream();
  const appr = document.getElementById("approvalsPill");
  if (appr) {
    const waiting = slice.some(
      (e) => e.task_id === "task_f5_agent" && e.event === "gate_result" && e.gate === "G8" && e.status === "fail"
    );
    appr.hidden = !waiting;
    appr.textContent = waiting ? "Approvals: confirm before submit" : "";
    appr.onclick = () => openExplain({ taskId: "task_f5_agent", gate: "G8", runId: activeRunId });
  }
  const attn = buildAttentionItems(slice);
  window.MotionDashboard?._palette?.setAttention(attn);
  if (explainCtx && window.MotionDashboard?._explain?.isOpen?.()) renderExplainPanel();
}

function showError(err, usedFallback) {
  const box = document.getElementById("error");
  box.hidden = false;
  box.innerHTML = `<strong>${usedFallback ? "Using embedded log" : "Could not load log"}</strong>
    <pre>${String(err.message || err)}</pre>`;
}

async function loadEventLogs() {
  const chunks = [];
  for (const url of LOG_URLS) {
    try {
      const res = await fetch(url, { cache: "no-store" });
      if (res.ok) chunks.push(await res.text());
    } catch (_e) {
      /* optional run log */
    }
  }
  if (chunks.length) return parseLog(chunks.join("\n"));
  return parseLog(EMBEDDED_LOG);
}

async function boot() {
  document.querySelectorAll("#viewNav button").forEach((b) => {
    b.addEventListener("click", () => setView(b.dataset.view));
  });
  document.querySelectorAll("[data-goto-view]").forEach((b) => {
    b.addEventListener("click", () => setView(b.dataset.gotoView));
  });
  document.querySelectorAll("[data-log-filter]").forEach((b) => {
    b.addEventListener("click", () => setLogFilter(b.dataset.logFilter));
  });
  document.getElementById("exportEvidence")?.addEventListener("click", downloadEvidence);
  document.querySelectorAll("#explainAudience button").forEach((b) => {
    b.addEventListener("click", () => {
      explainAudience = b.dataset.audience;
      document.querySelectorAll("#explainAudience button").forEach((x) => x.classList.toggle("on", x === b));
      renderExplainPanel();
    });
  });

  document.getElementById("railToggle")?.addEventListener("click", () => {
    const rail = document.getElementById("appRail");
    const btn = document.getElementById("railToggle");
    const open = !rail?.classList.contains("open");
    rail?.classList.toggle("open", open);
    document.body.classList.toggle("rail-open", open);
    btn?.setAttribute("aria-expanded", open ? "true" : "false");
  });
  document.getElementById("togglePipeline")?.addEventListener("click", (e) => {
    pipelineOpen = !pipelineOpen;
    document.getElementById("pipelineWrap").hidden = !pipelineOpen;
    e.currentTarget.textContent = pipelineOpen ? "Hide full timeline" : "Open full timeline";
    e.currentTarget.setAttribute("aria-expanded", pipelineOpen ? "true" : "false");
    if (pipelineOpen) renderPipelineActivity(runEvents());
  });
  document.getElementById("compareRunsToggle")?.addEventListener("change", (e) => {
    compareRunsOn = e.target.checked;
    renderComparePanel();
  });

  if (window.MotionDashboard) {
    MotionDashboard.init({
      thinkingSphereId: "thinkingSphere",
      morphIslandId: "morphIsland",
      storageMeterId: "storageMeter",
      fileDropId: "fileDrop",
      commandPaletteId: "commandPalette",
      explainDrawerId: "explainDrawer",
      onCommand: handlePaletteCommand,
      onEvidenceFile: (name) => {
        droppedEvidenceFile = name;
        if (explainCtx && MotionDashboard._explain?.isOpen?.()) renderExplainPanel();
      },
    });
  }

  if (window.FactoryBoard || window.FactoryPipeline) {
    const tz =
      typeof Intl !== "undefined" && Intl.DateTimeFormat
        ? Intl.DateTimeFormat().resolvedOptions().timeZone
        : "UTC";
    const init = window.FactoryBoard?.init || window.FactoryPipeline?.init;
    pipelineController = init(document.getElementById("pipelineRoot"), {
      onExplainEvent: (e) => openExplain(eventExplainCtx(e)),
    });
    if (pipelineController) {
      pipelineController._defaultTz = tz;
      window.pipelineReplay = pipelineController;
    }
  }

  const [bRes, jRes, m1, m2, accIdx, runCapRes, opsRes] = await Promise.all([
    fetch("./data/gov_baseline.json"),
    fetch("./data/journey.json"),
    fetch("./data/once-only-app.gov-manifest.json"),
    fetch("./data/certificate-app.gov-manifest.json"),
    fetch("./data/accountability/index.json"),
    fetch("./data/run-capabilities.json"),
    fetch("./data/operations.json"),
  ]);
  runCapabilities = await runCapRes.json();
  operationsData = await opsRes.json();
  renderOperations();
  for (const url of ["../capabilities/catalog.json", "./data/capabilities-catalog.json"]) {
    try {
      const r = await fetch(url, { cache: "no-store" });
      if (r.ok) {
        capabilityCatalog = await r.json();
        break;
      }
    } catch (_e) {
      /* try next */
    }
  }
  baseline = await bRes.json();
  journeyData = await jRes.json();
  manifestByRun.run_once_only_benefits = await m1.json();
  manifestByRun.run_certificate_request = await m2.json();
  accountabilityIndex = await accIdx.json();
  await Promise.all(
    accountabilityIndex.incidents.map(async (meta) => {
      const res = await fetch(`./data/accountability/${meta.file}`);
      accountabilityRecords[meta.id] = await res.json();
      if (meta.published) {
        for (const [aud, rel] of Object.entries(meta.published)) {
          const pRes = await fetch(`./data/accountability/${rel}`);
          accountabilityPublished[`${meta.id}:${aud}`] = await pRes.json();
        }
      }
    })
  );
  window.MotionDashboard?._palette?.setExtras(buildPaletteExtras());

  const params = new URLSearchParams(typeof location !== "undefined" ? location.search : "");
  const runParam = params.get("run");
  if (runParam && RUNS[runParam]) activeRunId = runParam;

  try {
    render(await loadEventLogs());
  } catch (err) {
    try {
      render(parseLog(EMBEDDED_LOG));
      showError(err, true);
    } catch (e2) {
      showError(e2, false);
    }
  }
  setView(activeView);
}

boot();