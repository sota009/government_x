/* Gov pack factory monitor — application logic (no build). */
const LOG_URL = "./sample-log.jsonl";
const GATE_META = {
  G1: "PII leak",
  G2: "Hidden oracle",
  G3: "Consent scope",
  G4: "Audit",
  G5: "Accessibility",
  G6: "Reuse + provenance",
  G7: "Purpose limitation",
  G8: "Agent interface (MCP)",
  G9: "Accountability disclosure",
};
const PIPELINE = ["Plan", "Build", "Test", "Gate", "Repair", "Deploy"];
const RUNS = {
  run_once_only_benefits: {
    label: "Once-only benefits",
    request: "gov/requests/once-only-benefits.md",
    blurb: "Cross-office reuse + citizen MCP",
  },
  run_certificate_request: {
    label: "Certificate request",
    request: "gov/requests/certificate-request.md",
    blurb: "Swapped request · same gov pack",
  },
  run_accountability_incidents: {
    label: "Accountability (F6/F7)",
    request: "gov/contracts/accountability-record.schema.json",
    blurb: "SYNTHETIC vendor incident records · G9 disclosure",
  },
};
const FIELDS = ["ts", "run_id", "task_id", "event", "actor", "status", "detail", "attempt", "gate"];

let allEvents = [];
let activeRunId = "run_once_only_benefits";
let activeView = "overview";
let logFilter = "all";
let baseline = null;
let journeyData = null;
let manifestByRun = {};
let f5Violation = false;
let accountabilityIndex = null;
let accountabilityRecords = {};
let accountabilityPublished = {};
let activeIncidentId = null;
let accountabilityAudience = "vendor_internal";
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
  document.querySelectorAll("#viewNav button").forEach((b) => {
    b.classList.toggle("on", b.dataset.view === view);
  });
  document.querySelectorAll("[data-view-panel]").forEach((p) => {
    p.hidden = p.dataset.viewPanel !== view;
  });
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

function renderCompliance(events) {
  if (!baseline) return;
  const tbody = document.getElementById("matrixBody");
  tbody.innerHTML = "";
  baseline.requirements.forEach((req) => {
    const st = complianceStatus(events, req.gate);
    const gate = req.gate || "—";
    const ref = req.legal_refs[0];
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td class="mono">${req.id}</td>
      <td>${req.title}</td>
      <td class="legal"><a href="${ref.url}" target="_blank" rel="noopener">${ref.name}</a>${
      ref.unverified ? ' <span class="tag">unverified</span>' : ""
    }</td>
      <td class="mono">${gate}</td>
      <td><span class="pill ${st}">${st}</span></td>
      <td class="mono"><a href="#view-logs" data-goto-logs="${gate}">gate log</a></td>`;
    tbody.appendChild(tr);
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
    el.innerHTML = `<strong>${seed}</strong> (${b.gate}) · ${b.note}`;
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
      <header><code>${t.name}</code>${violation ? '<span class="pill fail">F5 violation</span>' : ""}</header>
      <dl>
        <dt>scopes</dt><dd class="mono">${t.scopes.join(", ")}</dd>
        <dt>writes</dt><dd>${t.writes}</dd>
        <dt>requires_human_confirmation</dt><dd class="${confirm ? "ok" : "bad"}">${confirm}</dd>
        <dt>delegation</dt><dd class="mono">${t.delegation}</dd>
      </dl>`;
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
  const gates = Object.keys(GATE_META).map((g) => ({
    gate: g,
    label: GATE_META[g],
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
    card.innerHTML = `<code>${t}</code><span class="pill ${st}">${st}</span>`;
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
        li.innerHTML = `<time class="mono">${e.ts.slice(11, 19)}</time> <span>${e.task_id}</span> <em>${e.detail.slice(0, 48)}…</em>`;
        ul.appendChild(li);
      });
    root.appendChild(col);
  });
}

function renderLogStream() {
  const stream = document.getElementById("logStream");
  stream.innerHTML = "";
  runEvents()
    .filter((e) => {
      if (logFilter === "gates") return e.event === "gate_result";
      if (logFilter === "deploy") return e.event === "deploy";
      if (logFilter === "repair") return String(e.actor).startsWith("repair:");
      return true;
    })
    .forEach((e) => {
      const line = document.createElement("div");
      line.className = "log-line" + (e.status === "fail" ? " fail" : e.status === "pass" ? " pass" : "");
      line.dataset.task = e.task_id;
      line.dataset.gate = e.gate || "";
      line.textContent = `${e.ts}  ${e.event.padEnd(16)}  ${(e.gate || "—").padEnd(3)}  ${e.actor.padEnd(18)}  ${e.detail}`;
      stream.appendChild(line);
    });
}

function highlightLog({ taskId, gate }) {
  document.querySelectorAll(".log-line").forEach((l) => l.classList.remove("hl"));
  for (const l of document.querySelectorAll(".log-line")) {
    if (taskId && l.dataset.task !== taskId) continue;
    if (gate && l.dataset.gate !== gate) continue;
    l.classList.add("hl");
    l.scrollIntoView({ block: "nearest" });
    break;
  }
}

function handlePaletteCommand(cmd) {
  if (cmd === "view-overview") setView("overview");
  else if (cmd === "view-compliance") setView("compliance");
  else if (cmd === "view-journey") setView("journey");
  else if (cmd === "view-agent") setView("agent");
  else if (cmd === "view-manifest") setView("manifest");
  else if (cmd === "view-evidence") setView("evidence");
  else if (cmd === "view-accountability") setView("accountability");
  else if (cmd === "view-tasks") setView("tasks");
  else if (cmd === "view-logs") setView("logs");
  else if (cmd === "run-once-only") setActiveRun("run_once_only_benefits");
  else if (cmd === "run-certificate") setActiveRun("run_certificate_request");
  else if (cmd === "run-accountability") setActiveRun("run_accountability_incidents");
  else if (cmd.startsWith("seed-")) {
    setView("logs");
    highlightLog({ taskId: cmd.replace("seed-", "task_") });
  } else if (cmd.startsWith("gate-")) {
    setView("logs");
    setLogFilter("gates");
    highlightLog({ gate: cmd.replace("gate-", "") });
  }
}

function actorLabel(actor) {
  const t = actor?.type || "agent";
  const labels = { agent: "Agent", vendor_staff: "Vendor", agency_staff: "Agency" };
  return `${labels[t] || t} · ${actor?.id || ""}`;
}

function incidentMeta(id) {
  return accountabilityIndex?.incidents?.find((m) => m.id === id) || null;
}

function publicBlocked(record) {
  if (accountabilityAudience !== "public") return false;
  const meta = incidentMeta(record?.id);
  if (meta?.public_blocked || meta?.g9_public_ok === false) return true;
  return record.g9_public_publish_blocked === true;
}

function formatLegalRef(ref) {
  if (!ref) return "—";
  if (typeof ref === "string") return ref;
  if (typeof ref === "object") return ref.name || ref.url || JSON.stringify(ref);
  return String(ref);
}

async function accountabilityView(record, audience) {
  if (audience === "vendor_internal") return record;
  const key = `${record.id}:${audience}`;
  if (accountabilityPublished[key]) return accountabilityPublished[key];
  if (window.AccountabilityRedact?.redactRecord) {
    return window.AccountabilityRedact.redactRecord(record, audience);
  }
  return record;
}

async function renderAccountability() {
  const listEl = document.getElementById("accIncidentList");
  const detailEl = document.getElementById("accDetail");
  if (!listEl || !detailEl || !accountabilityIndex) return;

  listEl.innerHTML = "";
  for (const meta of accountabilityIndex.incidents) {
    const rec = accountabilityRecords[meta.id];
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = meta.id === activeIncidentId ? "on" : "";
    btn.innerHTML = `<strong>${meta.seed}</strong><br><span class="mono">${rec?.title?.slice(0, 48) || meta.id}…</span>`;
    btn.addEventListener("click", () => {
      activeIncidentId = meta.id;
      renderAccountability();
    });
    li.appendChild(btn);
    listEl.appendChild(li);
  }

  const record = accountabilityRecords[activeIncidentId];
  if (!record) {
    detailEl.innerHTML = "<p class='hint'>Select an incident.</p>";
    return;
  }

  if (publicBlocked(record)) {
    detailEl.innerHTML = `<div class="acc-blocked" id="accPublicBlocked">
      <strong>Public view blocked</strong> — G9 has not passed for this incident (F7 leaky export).
      Switch to Vendor internal or Agency, or resolve disclosure failures first.
    </div>`;
    return;
  }

  const view = await accountabilityView(record, accountabilityAudience);
  const stIdx = ACC_STATUS_ORDER.indexOf(record.status);
  const stepper = ACC_STATUS_ORDER.map((s, i) => {
    const cls = s === record.status ? "on" : i < stIdx ? "done" : "";
    return `<span class="acc-step ${cls}">${s}</span>`;
  }).join("");

  const timeline = (view.timeline || [])
    .map(
      (t) =>
        `<li><time class="mono">${t.at}</time> — ${actorLabel(t.actor)}: ${t.action}</li>`
    )
    .join("");

  const gates = (view.verification?.gates || [])
    .map((g) => `<span class="pill ${g.status === "pass" ? "pass" : g.status === "fail" ? "fail" : "pending"}">${g.gate} ${g.status}</span>`)
    .join(" ");

  detailEl.innerHTML = `
    <h4 style="margin:0 0 4px">${view.title}</h4>
    <p class="mono hint">${view.id} · audience=${accountabilityAudience}</p>
    <div class="acc-stepper">${stepper}</div>
    <dl class="acc-dl">
      <dt>Trigger</dt><dd>${view.trigger?.type} · ${formatLegalRef(view.trigger?.legal_ref)}</dd>
      <dt>Effective</dt><dd>${view.trigger?.effective_date}</dd>
      <dt>Impact</dt><dd>${(view.impact?.programs || []).join(", ")} · harm=${view.impact?.citizen_harm} · cases=${view.impact?.affected_cases_count}</dd>
      <dt>Root cause</dt><dd>${view.root_cause || "—"}</dd>
    </dl>
    <h5 style="margin:16px 0 6px;font-size:12px">Timeline</h5>
    <ol class="acc-timeline">${timeline}</ol>
    <h5 style="margin:16px 0 6px;font-size:12px">Verification</h5>
    <p>${gates} · regression ${view.verification?.regression_cases_rerun ?? 0} · mismatches ${view.verification?.rerun_mismatches ?? 0}</p>
    <h5 style="margin:16px 0 6px;font-size:12px">Remediation</h5>
    <p class="hint">Reprocess ${view.remediation?.cases_to_reprocess ?? 0} · notices=${view.remediation?.notices_required} · appeal=${view.remediation?.appeal_rights_notice}</p>
    <h5 style="margin:16px 0 6px;font-size:12px">Improvement</h5>
    <p>${view.improvement || "—"}</p>
    <div class="acc-export">
      <button type="button" id="accExportJson">Export JSON (${accountabilityAudience})</button>
      <button type="button" id="accExportHtml">Export printable HTML</button>
    </div>
    <pre class="mono" style="max-height:200px;overflow:auto;background:var(--raised);padding:10px;border-radius:8px;font-size:10px">${JSON.stringify(view, null, 2)}</pre>
  `;

  document.getElementById("accExportJson")?.addEventListener("click", () => exportAccountability("json", view));
  document.getElementById("accExportHtml")?.addEventListener("click", () => exportAccountability("html", view, record));
}

function exportAccountability(kind, view, fullRecord) {
  const base = `${view.id}_${accountabilityAudience}`;
  if (kind === "json") {
    const blob = new Blob([JSON.stringify(view, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${base}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
    return;
  }
  const html = `<!doctype html><html><head><meta charset=utf-8><title>${view.title}</title>
<style>body{font-family:system-ui,sans-serif;max-width:720px;margin:2rem auto;line-height:1.5}
h1{font-size:1.25rem} .meta{color:#666;font-size:0.85rem} pre{background:#f4f4f5;padding:12px;font-size:11px}</style></head><body>
<h1>${view.title}</h1>
<p class="meta">${view.id} · audience ${accountabilityAudience} · SYNTHETIC demo</p>
<p><strong>Status:</strong> ${view.status}</p>
<p><strong>Trigger:</strong> ${view.trigger?.type} — ${view.trigger?.legal_ref}</p>
<p><strong>Impact:</strong> citizen harm ${view.impact?.citizen_harm}; affected cases ${view.impact?.affected_cases_count}</p>
<p><strong>Improvement:</strong> ${view.improvement || ""}</p>
<pre>${JSON.stringify(view, null, 2)}</pre>
</body></html>`;
  const blob = new Blob([html], { type: "text/html" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${base}.html`;
  a.click();
  URL.revokeObjectURL(a.href);
}

function renderGates(events) {
  const root = document.getElementById("gateList");
  if (!root) return;
  root.innerHTML = "";
  Object.entries(GATE_META).forEach(([id, lab]) => {
    const { overall, sawFail } = latestGateStatus(events, id);
    const mark = overall === "fail" ? "fail" : overall === "pass" ? "pass" : "";
    const statusText =
      overall === "pass" && sawFail ? "fail → pass" : overall === "pass" ? "pass" : overall === "fail" ? "fail" : "pending";
    const row = document.createElement("div");
    row.className = "gate-row";
    const svg =
      mark === "fail"
        ? `<svg viewBox="0 0 24 24"><path d="M7 7l10 10M17 7 7 17"/></svg>`
        : `<svg viewBox="0 0 24 24"><path d="M6 12.5l4 4L18 8"/></svg>`;
    row.innerHTML = `
      <span class="stamp ${mark}">${svg}</span>
      <span class="gate-id">${id}</span>
      <span class="gate-lab">${lab}</span>
      <span class="gate-status ${mark}">${statusText}</span>`;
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
  document.getElementById("requestMeta").textContent = meta?.request || "";
  renderPipelineActivity(slice);
  renderGates(slice);
  renderTaskBoard(slice);
  renderCompliance(slice);
  renderJourney();
  renderConsentMcp(slice);
  renderManifest();
  renderEvidence(slice);
  renderLogStream();
  renderAccountability();
  if (window.MotionDashboard) MotionDashboard.updateFromLog(slice, {});
}

function showError(err, usedFallback) {
  const box = document.getElementById("error");
  box.hidden = false;
  box.innerHTML = `<strong>${usedFallback ? "Using embedded log" : "Could not load log"}</strong>
    <pre>${String(err.message || err)}</pre>`;
}

async function boot() {
  document.querySelectorAll("#viewNav button").forEach((b) => {
    b.addEventListener("click", () => setView(b.dataset.view));
  });
  document.querySelectorAll("[data-log-filter]").forEach((b) => {
    b.addEventListener("click", () => setLogFilter(b.dataset.logFilter));
  });
  document.getElementById("exportEvidence")?.addEventListener("click", downloadEvidence);
  document.querySelectorAll("#accAudience button").forEach((b) => {
    b.addEventListener("click", () => {
      accountabilityAudience = b.dataset.audience;
      document.querySelectorAll("#accAudience button").forEach((x) => x.classList.toggle("on", x === b));
      renderAccountability();
    });
  });

  if (window.MotionDashboard) {
    MotionDashboard.init({
      thinkingSphereId: "thinkingSphere",
      morphIslandId: "morphIsland",
      storageMeterId: "storageMeter",
      fileDropId: "fileDrop",
      commandPaletteId: "commandPalette",
      onCommand: handlePaletteCommand,
    });
  }

  const [bRes, jRes, m1, m2, accIdx] = await Promise.all([
    fetch("./data/gov_baseline.json"),
    fetch("./data/journey.json"),
    fetch("./data/once-only-app.gov-manifest.json"),
    fetch("./data/certificate-app.gov-manifest.json"),
    fetch("./data/accountability/index.json"),
  ]);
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
  activeIncidentId = accountabilityIndex.incidents[0]?.id || null;

  try {
    const res = await fetch(LOG_URL, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    render(parseLog(await res.text()));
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