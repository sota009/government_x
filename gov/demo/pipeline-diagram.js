/* Animated factory pipeline diagram + replay (sample data only). */
(() => {
  const STAGES = [
    { id: "request", label: "Request" },
    { id: "plan", label: "Plan" },
    { id: "design", label: "Design" },
    { id: "design_check", label: "Design check" },
    { id: "build", label: "Build" },
    { id: "gov_check", label: "Government checks" },
    { id: "ci", label: "CI before merge" },
    { id: "merge", label: "Merge" },
    { id: "deploy_dev", label: "Deploy to dev" },
    { id: "production", label: "Production" },
  ];

  const STAGE_INDEX = Object.fromEntries(STAGES.map((s, i) => [s.id, i]));

  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;

  function stageFromEvent(e) {
    if (e.stage && STAGE_INDEX[e.stage] !== undefined) return e.stage;
    if (e.event === "task_created") return "request";
    if (e.event === "design_review") return "design_check";
    if (e.event === "ci_result") return "ci";
    if (e.event === "gate_result") return "gov_check";
    if (e.event === "deploy") {
      if (/production/i.test(e.detail)) return "production";
      return "deploy_dev";
    }
    if (e.event === "attempt_started" || e.event === "attempt_finished") {
      if (String(e.actor).startsWith("repair:design") || /design/i.test(e.detail)) return "design";
      if (String(e.actor).startsWith("repair:ci") || /ci/i.test(e.detail)) return "ci";
      if (e.attempt > 1 && String(e.actor).startsWith("repair:")) return "gov_check";
      return "build";
    }
    return "plan";
  }

  function actorLabel(actor) {
    if (!actor) return "Factory";
    if (actor.startsWith("worker:w_00")) return "Planner agent";
    if (actor.startsWith("worker:w_02")) return "Design agent";
    if (actor.startsWith("worker:")) return "Build agent";
    if (actor.startsWith("repair:design")) return "Design repair agent";
    if (actor.startsWith("repair:ci")) return "CI fix agent";
    if (actor.startsWith("repair:")) return "Repair agent";
    if (actor.startsWith("reviewer:")) return "Design reviewer";
    if (actor === "ci:runner") return "CI runner";
    if (actor === "factory") return "Orchestrator";
    if (actor.startsWith("monitor:")) return "Release monitor";
    return actor.replace(/_/g, " ");
  }

  function buildStateAt(events, endIndex) {
    const slice = events.slice(0, endIndex + 1);
    const tasks = new Map();
    let activeStage = "request";
    let action = "Waiting for request";
    let activeActor = "factory";
    let designLoop = false;
    let ciLoop = false;
    let govFail = false;
    let designFail = false;
    let ciFail = false;
    let lastFailEvent = null;

    slice.forEach((e) => {
      const stage = stageFromEvent(e);
      activeStage = stage;
      activeActor = e.actor;
      action = e.detail;
      if (e.pipeline_loop === "design_repair") designLoop = true;
      if (e.pipeline_loop === "ci_repair") ciLoop = true;
      if (e.event === "design_review" && e.status === "fail") {
        designFail = true;
        designLoop = true;
        lastFailEvent = e;
      }
      if (e.event === "design_review" && e.status === "pass") {
        designFail = false;
        if (e.pipeline_loop !== "design_repair") designLoop = false;
      }
      if (e.event === "ci_result" && e.status === "fail") {
        ciFail = true;
        ciLoop = true;
        lastFailEvent = e;
      }
      if (e.event === "ci_result" && e.status === "pass") {
        ciFail = false;
        ciLoop = false;
      }
      if (e.event === "gate_result" && e.status === "fail") {
        govFail = true;
        lastFailEvent = e;
      }
      if (e.event === "gate_result" && e.status === "pass" && e.gate === "G6") govFail = false;

      if (!tasks.has(e.task_id)) {
        tasks.set(e.task_id, { id: e.task_id, status: "queued", action: "", actor: "" });
      }
      const t = tasks.get(e.task_id);
      if (e.event === "task_created") {
        t.status = "queued";
        t.action = e.detail;
      } else if (e.event === "attempt_started") {
        t.status = String(e.actor).startsWith("repair:") ? "repair" : "running";
        t.action = e.detail;
        t.actor = e.actor;
      } else if (e.event === "attempt_finished") {
        t.status = "running";
        t.action = e.detail;
      } else if (e.event === "design_review") {
        t.status = e.status === "fail" ? "blocked" : "running";
        t.action = e.detail;
      } else if (e.event === "ci_result") {
        t.status = e.status === "fail" ? "blocked" : "running";
        t.action = e.detail;
      } else if (e.event === "gate_result") {
        t.status = e.status === "fail" ? "blocked" : "done";
        t.action = e.detail;
      } else if (e.event === "deploy") {
        t.status = "done";
        t.action = e.detail;
      }
    });

    if (!slice.length) {
      return {
        activeStage: "request",
        action: "No events yet",
        activeActor: "factory",
        designLoop: false,
        ciLoop: false,
        tasks: [],
        lastFailEvent: null,
      };
    }

    return {
      activeStage,
      action,
      activeActor,
      designLoop,
      ciLoop,
      designFail,
      ciFail,
      govFail,
      tasks: [...tasks.values()],
      lastFailEvent,
      currentEvent: slice[slice.length - 1],
    };
  }

  function formatTs(iso, tzLabel) {
    const d = new Date(iso);
    const utc = d.toISOString().replace("T", " ").slice(0, 19) + " UTC";
    const local = d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
    return { utc, local: `${local} (${tzLabel})` };
  }

  function init(root, hooks) {
    if (!root) return null;
    const diagram = root.querySelector("[data-pipeline-svg-wrap]");
    const token = root.querySelector("[data-pipeline-token]");
    const loopDesign = root.querySelector("[data-loop-design]");
    const loopCi = root.querySelector("[data-loop-ci]");
    const statusEl = root.querySelector("[data-pipeline-status]");
    const taskList = root.querySelector("[data-pipeline-tasks]");
    const scrub = root.querySelector("[data-replay-scrub]");
    const scrubLabel = root.querySelector("[data-replay-label]");
    const history = root.querySelector("[data-replay-history]");
    const nodes = [...root.querySelectorAll("[data-stage-id]")];
    let events = [];
    let replayIdx = 0;
    let animToken = 0;
    let tzLabel = "local";

    const nodeCenter = (id) => {
      const el = root.querySelector(`[data-stage-id="${id}"]`);
      if (!el) return { x: 0, y: 0 };
      const wrap = diagram.getBoundingClientRect();
      const r = el.getBoundingClientRect();
      return { x: r.left - wrap.left + r.width / 2, y: r.top - wrap.top + r.height / 2 };
    };

    function pulseLoop(el, on) {
      if (!el) return;
      el.classList.toggle("loop-active", on);
      if (reduce || !on) {
        el.style.strokeDashoffset = on ? "0" : "8";
        return;
      }
      let t = 0;
      const tick = () => {
        if (!el.classList.contains("loop-active")) return;
        t += 0.04;
        el.style.strokeDashoffset = String(8 - (t % 1) * 16);
        requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    }

    function moveToken(stage, instant) {
      const c = nodeCenter(stage);
      if (!token) return;
      if (reduce || instant) {
        token.style.transform = `translate(${c.x - 10}px, ${c.y - 10}px)`;
        return;
      }
      const start = token.getBoundingClientRect();
      const wrap = diagram.getBoundingClientRect();
      const sx = start.left - wrap.left;
      const sy = start.top - wrap.top;
      const dx = c.x - 10 - sx;
      const dy = c.y - 10 - sy;
      const myAnim = ++animToken;
      const dur = 420;
      const t0 = performance.now();
      const step = (now) => {
        if (myAnim !== animToken) return;
        const p = Math.min(1, (now - t0) / dur);
        const ease = 1 - (1 - p) ** 3;
        token.style.transform = `translate(${sx + dx * ease}px, ${sy + dy * ease}px)`;
        if (p < 1) requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    }

    function highlightStages(active, st) {
      nodes.forEach((n) => {
        const id = n.dataset.stageId;
        n.classList.toggle("stage-on", id === active);
        const fail =
          (id === "design_check" && st.designFail) ||
          (id === "ci" && st.ciFail) ||
          (id === "gov_check" && st.govFail);
        n.classList.toggle("stage-fail", fail);
      });
    }

    function renderTasks(st) {
      if (!taskList) return;
      taskList.innerHTML = "";
      st.tasks.forEach((t) => {
        const li = document.createElement("li");
        const pill = document.createElement("span");
        pill.className = `pill ${t.status === "done" ? "pass" : t.status === "blocked" ? "fail" : t.status === "repair" ? "repair" : "pending"}`;
        pill.textContent = t.status;
        li.appendChild(pill);
        const body = document.createElement("div");
        body.innerHTML = `<strong>${t.id.replace(/^task_/, "").replace(/_/g, " ")}</strong>
          <p>${t.action ? t.action.slice(0, 120) : "—"}</p>
          <small>${t.actor ? actorLabel(t.actor) : ""}</small>`;
        li.appendChild(body);
        taskList.appendChild(li);
      });
    }

    function applyState(idx, instant) {
      replayIdx = idx;
      const st = buildStateAt(events, idx);
      highlightStages(st.activeStage, st);
      moveToken(st.activeStage, instant);
      pulseLoop(loopDesign, st.designLoop);
      pulseLoop(loopCi, st.ciLoop);
      if (statusEl) {
        statusEl.innerHTML = `<strong>${actorLabel(st.activeActor)}</strong>
          <span>${st.action}</span>`;
      }
      renderTasks(st);
      if (scrub) scrub.value = String(idx);
      if (scrubLabel && events[idx]) {
        const f = formatTs(events[idx].ts, tzLabel);
        scrubLabel.textContent = `${f.utc} · ${f.local} · step ${idx + 1}/${events.length}`;
      }
      if (history) {
        [...history.querySelectorAll("button")].forEach((btn, i) => {
          btn.classList.toggle("on", i === idx);
        });
      }
      if (hooks?.onReplayIndex) hooks.onReplayIndex(idx, events[idx], st);
    }

    function buildHistory() {
      if (!history) return;
      history.replaceChildren();
      events.forEach((e, i) => {
        const btn = document.createElement("button");
        btn.type = "button";
        const f = formatTs(e.ts, tzLabel);
        btn.innerHTML = `<time class="mono">${f.utc}</time><span>${e.detail.slice(0, 72)}</span>`;
        btn.addEventListener("click", () => {
          applyState(i, reduce);
          if (hooks?.onExplainEvent) hooks.onExplainEvent(e, i);
        });
        history.appendChild(btn);
      });
    }

    scrub?.addEventListener("input", () => applyState(Number(scrub.value), reduce));

    root.querySelector("[data-replay-start]")?.addEventListener("click", () => applyState(0, true));
    root.querySelector("[data-replay-end]")?.addEventListener("click", () => applyState(Math.max(0, events.length - 1), true));
    root.querySelector("[data-replay-step-back]")?.addEventListener("click", () => applyState(Math.max(0, replayIdx - 1), reduce));
    root.querySelector("[data-replay-step-fwd]")?.addEventListener("click", () =>
      applyState(Math.min(events.length - 1, replayIdx + 1), reduce)
    );

    return {
      setTimezoneLabel(label) {
        tzLabel = label || "local";
        buildHistory();
        applyState(replayIdx, true);
      },
      setEvents(runEvents) {
        events = runEvents.filter((e) => e.run_id);
        if (scrub) {
          scrub.min = "0";
          scrub.max = String(Math.max(0, events.length - 1));
        }
        buildHistory();
        applyState(events.length ? events.length - 1 : 0, true);
      },
      goToIndex(i) {
        applyState(Math.max(0, Math.min(events.length - 1, i)), reduce);
      },
      getState: () => buildStateAt(events, replayIdx),
    };
  }

  window.FactoryPipeline = { STAGES, stageFromEvent, actorLabel, buildStateAt, init, formatTs };
})();