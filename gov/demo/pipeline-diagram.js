/* Factory pipeline — SVG flow, partial repair loops, replay (sample data only). */
(() => {
  const STAGES = [
    { id: "request", label: "Request", short: "Req" },
    { id: "plan", label: "Plan", short: "Plan" },
    { id: "design", label: "Design", short: "Design" },
    { id: "design_check", label: "Design check", short: "D chk" },
    { id: "build", label: "Build", short: "Build" },
    { id: "gov_check", label: "Government checks", short: "Gov" },
    { id: "ci", label: "CI before merge", short: "CI" },
    { id: "merge", label: "Merge", short: "Merge" },
    { id: "deploy_dev", label: "Deploy to dev", short: "Dev" },
    { id: "production", label: "Production", short: "Prod" },
  ];
  const STAGE_INDEX = Object.fromEntries(STAGES.map((s, i) => [s.id, i]));
  const VB_W = 1200;
  const VB_H = 340;
  const NODE_W = 96;
  const NODE_H = 52;
  const ROW_Y = 168;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;

  function stageFromEvent(e) {
    if (e.stage && STAGE_INDEX[e.stage] !== undefined) return e.stage;
    if (e.event === "task_created") return "request";
    if (e.event === "design_review") return "design_check";
    if (e.event === "ci_result") return "ci";
    if (e.event === "gate_result") return "gov_check";
    if (e.event === "deploy") return /production/i.test(e.detail) ? "production" : /merge/i.test(e.detail) ? "merge" : "deploy_dev";
    if (e.event === "attempt_started" || e.event === "attempt_finished") {
      if (String(e.actor).startsWith("repair:design") || (e.stage === "design")) return "design";
      if (String(e.actor).startsWith("repair:ci")) return "ci";
      if (e.stage === "gov_check" || String(e.actor).startsWith("repair:fix")) return "gov_check";
      if (e.stage === "build") return "build";
      if (e.stage === "plan") return "plan";
      return "build";
    }
    return "plan";
  }

  function actorLabel(actor) {
    if (!actor) return "Orchestrator";
    const map = {
      factory: "Orchestrator",
      "worker:w_00": "Planner agent",
      "worker:w_02": "Design agent",
      "worker:w_04": "Build agent",
      "worker:w_06": "Compliance agent",
      "repair:design_layout": "Design repair agent",
      "repair:ci_lint": "CI fix agent",
      "repair:fix_provenance": "Government repair agent",
      "reviewer:design": "Design reviewer",
      "ci:runner": "CI runner",
      "monitor:release": "Release monitor",
    };
    if (map[actor]) return map[actor];
    if (actor.startsWith("worker:")) return "Build agent";
    if (actor.startsWith("repair:")) return "Repair agent";
    return actor.replace(/_/g, " ");
  }

  function nodeX(index) {
    const pad = 56;
    const span = VB_W - pad * 2 - NODE_W;
    return pad + (span * index) / (STAGES.length - 1);
  }

  function buildStateAt(events, endIndex) {
    const slice = events.slice(0, endIndex + 1);
    const nodeState = Object.fromEntries(STAGES.map((s) => [s.id, { status: "pending", reason: "" }]));
    const agentsOnStage = Object.fromEntries(STAGES.map((s) => [s.id, []]));
    let designLoop = false;
    let ciLoop = false;
    let designAttempt = 1;
    let designAttemptMax = 3;
    let ciAttempt = 1;
    let ciAttemptMax = 2;
    let loopTravel = null;
    let activeStage = "request";
    let primaryActor = "factory";
    let primaryAction = "Waiting";
    const openAttempts = new Map();
    const agentRows = new Map();

    const setNode = (id, status, reason) => {
      const cur = nodeState[id];
      if (status === "fail" || cur.status === "pending" || cur.status === "active") {
        nodeState[id] = { status, reason: reason || cur.reason };
      }
    };

    slice.forEach((e, idx) => {
      const stage = stageFromEvent(e);
      activeStage = stage;
      primaryActor = e.actor;
      primaryAction = e.detail;

      if (e.pipeline_loop === "design_repair") designLoop = true;
      if (e.pipeline_loop === "ci_repair") ciLoop = true;

      if (e.event === "attempt_started") {
        openAttempts.set(e.actor, { attempt: e.attempt, stage, action: e.detail, task: e.task_id });
        setNode(stage, "active", "");
        if (e.attempt >= 2 && stage === "design") designAttempt = e.attempt;
        if (e.pipeline_loop === "ci_repair") ciAttempt = Math.max(ciAttempt, e.attempt || 1);
      }
      if (e.event === "attempt_finished") {
        const o = openAttempts.get(e.actor);
        if (o && o.attempt === e.attempt) openAttempts.delete(e.actor);
        setNode(stage, nodeState[stage].status === "fail" ? "fail" : "pass", nodeState[stage].reason);
      }

      if (e.event === "design_review") {
        setNode("design_check", e.status === "fail" ? "fail" : "pass", e.status === "fail" ? e.detail.slice(0, 48) : "");
        if (e.status === "fail") {
          designLoop = true;
          loopTravel = "design";
          designAttempt = 2;
        } else {
          setNode("design", "pass", "");
          designLoop = false;
          loopTravel = null;
        }
        openAttempts.set(e.actor, { attempt: 1, stage: "design_check", action: e.detail, task: e.task_id });
      }

      if (e.event === "ci_result") {
        setNode("ci", e.status === "fail" ? "fail" : "pass", e.status === "fail" ? e.detail.slice(0, 48) : "");
        if (e.status === "fail") {
          ciLoop = true;
          loopTravel = "ci";
          ciAttempt = 1;
          openAttempts.set(e.actor, { attempt: 1, stage: "ci", action: e.detail, task: e.task_id });
        } else {
          ciLoop = false;
          loopTravel = null;
          setNode("merge", "pass", "");
          openAttempts.delete(e.actor);
        }
      }

      if (e.event === "gate_result") {
        setNode("gov_check", e.status === "fail" ? "fail" : "pass", e.status === "fail" ? e.detail.slice(0, 48) : "");
      }

      if (e.event === "task_created") {
        setNode("request", "pass", "");
        setNode("plan", "active", "");
      }
      if (e.event === "deploy") {
        setNode(stage, "pass", "");
      }

      const hi = STAGE_INDEX[stage];
      STAGES.forEach((s, i) => {
        if (i < hi && nodeState[s.id].status === "pending") nodeState[s.id] = { status: "pass", reason: "" };
      });
    });

    STAGES.forEach((s) => {
      agentsOnStage[s.id] = [];
    });
    openAttempts.forEach((o, actor) => {
      agentsOnStage[o.stage].push({ actor, action: o.action, label: actorLabel(actor) });
      agentRows.set(actor, {
        actor,
        name: actorLabel(actor),
        task: o.task.replace(/^task_/, "").replace(/_/g, " "),
        status: actor.startsWith("repair:") ? "repairing" : actor.startsWith("reviewer:") ? "reviewing" : "working",
        action: o.action,
        stage: o.stage,
      });
    });

    if (!agentRows.size && slice.length) {
      agentRows.set(primaryActor, {
        actor: primaryActor,
        name: actorLabel(primaryActor),
        task: slice[slice.length - 1].task_id.replace(/^task_/, "").replace(/_/g, " "),
        status: "working",
        action: primaryAction,
        stage: activeStage,
      });
    }

    return {
      activeStage,
      primaryActor,
      primaryAction,
      designLoop,
      ciLoop,
      designAttempt,
      designAttemptMax,
      ciAttempt,
      ciAttemptMax,
      loopTravel,
      nodeState,
      agentsOnStage,
      agentRows: [...agentRows.values()],
      currentEvent: slice[slice.length - 1],
    };
  }

  function formatTimeLine(iso, tzId) {
    const d = new Date(iso);
    const utc = d.toISOString().replace("T", " ").slice(0, 19) + " UTC";
    const loc = d.toLocaleString("en-US", {
      timeZone: tzId,
      dateStyle: "medium",
      timeStyle: "short",
    });
    const abbr =
      tzId === "Asia/Tokyo"
        ? "JST"
        : new Intl.DateTimeFormat("en-US", { timeZone: tzId, timeZoneName: "short" })
            .formatToParts(d)
            .find((p) => p.type === "timeZoneName")?.value || tzId;
    return `${utc} · ${loc} ${abbr} · step`;
  }

  function init(root, hooks) {
    if (!root) return null;
    const svg = root.querySelector("[data-pipeline-svg]");
    const agentBody = root.querySelector("[data-pipeline-agents]");
    const scrub = root.querySelector("[data-replay-scrub]");
    const timeLine = root.querySelector("[data-replay-label]");
    const playBtn = root.querySelector("[data-replay-play]");
    const history = root.querySelector("[data-replay-history]");

    const geom = { nodes: {}, designLoopPath: null, ciLoopPath: null };
    let events = [];
    let replayIdx = 0;
    let playTimer = null;
    let loopAnim = 0;
    let tzId = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

    function buildSvg() {
      if (!svg) return;
      svg.innerHTML = "";
      const defs = document.createElementNS("http://www.w3.org/2000/svg", "defs");
      defs.innerHTML = `<marker id="arrow" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0,0 L6,3 L0,6 Z" fill="#525252"/></marker>
        <marker id="arrow-red" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0,0 L6,3 L0,6 Z" fill="#b91c1c"/></marker>`;
      svg.appendChild(defs);

      const mainG = document.createElementNS("http://www.w3.org/2000/svg", "g");
      for (let i = 0; i < STAGES.length - 1; i++) {
        const x1 = nodeX(i) + NODE_W;
        const x2 = nodeX(i + 1);
        const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
        line.setAttribute("x1", String(x1));
        line.setAttribute("y1", String(ROW_Y + NODE_H / 2));
        line.setAttribute("x2", String(x2 - 4));
        line.setAttribute("y2", String(ROW_Y + NODE_H / 2));
        line.setAttribute("class", "pipe-edge");
        line.setAttribute("marker-end", "url(#arrow)");
        mainG.appendChild(line);
      }
      svg.appendChild(mainG);

      const xD = nodeX(2) + NODE_W / 2;
      const xC = nodeX(3) + NODE_W / 2;
      const designPath = document.createElementNS("http://www.w3.org/2000/svg", "path");
      designPath.setAttribute("d", `M ${xC} ${ROW_Y} C ${xC} ${ROW_Y - 70}, ${xD} ${ROW_Y - 70}, ${xD} ${ROW_Y}`);
      designPath.setAttribute("class", "pipe-loop pipe-loop-design");
      designPath.dataset.loop = "design";
      geom.designLoopPath = designPath;
      svg.appendChild(designPath);

      const xCi = nodeX(6) + NODE_W / 2;
      const ciPath = document.createElementNS("http://www.w3.org/2000/svg", "path");
      ciPath.setAttribute(
        "d",
        `M ${xCi + NODE_W / 2 - 8} ${ROW_Y + NODE_H / 2} C ${xCi + 110} ${ROW_Y + NODE_H / 2}, ${xCi + 110} ${ROW_Y + NODE_H + 72}, ${xCi} ${ROW_Y + NODE_H + 72} C ${xCi - 110} ${ROW_Y + NODE_H + 72}, ${xCi - 110} ${ROW_Y + NODE_H / 2}, ${xCi - 8} ${ROW_Y + NODE_H / 2}`
      );
      ciPath.setAttribute("class", "pipe-loop pipe-loop-ci");
      ciPath.dataset.loop = "ci";
      geom.ciLoopPath = ciPath;
      svg.appendChild(ciPath);

      const counterDesign = document.createElementNS("http://www.w3.org/2000/svg", "text");
      counterDesign.setAttribute("class", "loop-counter");
      counterDesign.setAttribute("x", String((xD + xC) / 2));
      counterDesign.setAttribute("y", String(ROW_Y - 78));
      counterDesign.dataset.counter = "design";
      counterDesign.textContent = "";
      svg.appendChild(counterDesign);

      const counterCi = document.createElementNS("http://www.w3.org/2000/svg", "text");
      counterCi.setAttribute("class", "loop-counter");
      counterCi.setAttribute("x", String(xCi));
      counterCi.setAttribute("y", String(ROW_Y + NODE_H + 92));
      counterCi.dataset.counter = "ci";
      counterCi.textContent = "";
      svg.appendChild(counterCi);

      STAGES.forEach((s, i) => {
        const g = document.createElementNS("http://www.w3.org/2000/svg", "g");
        g.setAttribute("class", "pipe-node-g");
        g.setAttribute("transform", `translate(${nodeX(i)}, ${ROW_Y})`);
        g.dataset.stageId = s.id;
        g.innerHTML = `<rect class="pipe-node-rect" width="${NODE_W}" height="${NODE_H}" rx="8"/>
          <text class="pipe-node-label" x="${NODE_W / 2}" y="20">${s.label}</text>
          <g class="pipe-node-check" transform="translate(${NODE_W - 18}, 4)"></g>
          <foreignObject class="pipe-node-chip" x="4" y="${NODE_H + 4}" width="${NODE_W + 40}" height="40">
            <div xmlns="http://www.w3.org/1999/xhtml" class="node-reason"></div>
          </foreignObject>
          <g class="pipe-agents" transform="translate(4, 28)"></g>`;
        svg.appendChild(g);
        geom.nodes[s.id] = g;
      });

      const loopTok = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      loopTok.setAttribute("r", "8");
      loopTok.setAttribute("class", "pipe-loop-token");
      loopTok.setAttribute("visibility", "hidden");
      loopTok.dataset.loopToken = "1";
      svg.appendChild(loopTok);
    }

    function renderAgentsOnNode(stageId, agents) {
      const g = geom.nodes[stageId]?.querySelector(".pipe-agents");
      if (!g) return;
      g.innerHTML = "";
      agents.slice(0, 3).forEach((a, i) => {
        const ag = document.createElementNS("http://www.w3.org/2000/svg", "g");
        ag.setAttribute("transform", `translate(0, ${i * 22})`);
        ag.innerHTML = `<circle class="agent-avatar" r="9" cx="9" cy="9"/>
          <text class="agent-initial" x="9" y="12">${a.label.slice(0, 1)}</text>
          <foreignObject x="22" y="-2" width="200" height="36">
            <div xmlns="http://www.w3.org/1999/xhtml" class="agent-action">${a.action.slice(0, 56)}</div>
          </foreignObject>`;
        g.appendChild(ag);
      });
    }

    function paintNode(id, st) {
      const g = geom.nodes[id];
      if (!g) return;
      const rect = g.querySelector(".pipe-node-rect");
      const chip = g.querySelector(".node-reason");
      const check = g.querySelector(".pipe-node-check");
      rect.classList.remove("pending", "active", "fail", "pass");
      rect.classList.add(st.status);
      g.classList.toggle("loop-lit", false);
      chip.textContent = st.status === "fail" ? st.reason : "";
      chip.parentElement.classList.toggle("show", st.status === "fail");
      check.innerHTML =
        st.status === "pass"
          ? '<circle r="7" cx="7" cy="7" class="ok-dot"/><path class="ok-mark" d="M4 7 L6.5 9.5 L11 5"/>'
          : "";
    }

    function animateLoop(pathEl, on) {
      const token = svg.querySelector("[data-loop-token]");
      if (!pathEl || !token) return;
      if (!on) {
        token.setAttribute("visibility", "hidden");
        cancelAnimationFrame(loopAnim);
        return;
      }
      token.setAttribute("visibility", "visible");
      const len = pathEl.getTotalLength();
      if (reduce) {
        const p = pathEl.getPointAtLength(len * 0.5);
        token.setAttribute("cx", String(p.x));
        token.setAttribute("cy", String(p.y));
        return;
      }
      let t0 = performance.now();
      const tick = (now) => {
        if (token.getAttribute("visibility") === "hidden") return;
        const p = ((now - t0) / 1400) % 1;
        const pt = pathEl.getPointAtLength(p * len);
        token.setAttribute("cx", String(pt.x));
        token.setAttribute("cy", String(pt.y));
        loopAnim = requestAnimationFrame(tick);
      };
      loopAnim = requestAnimationFrame(tick);
    }

    function renderAgentTable(rows) {
      if (!agentBody) return;
      agentBody.innerHTML = "";
      if (!rows.length) {
        agentBody.innerHTML = `<tr><td colspan="4" class="hint">No agents active at this moment.</td></tr>`;
        return;
      }
      rows.forEach((r) => {
        const tr = document.createElement("tr");
        const stCls = r.status === "repairing" ? "repair" : r.status === "reviewing" ? "warn" : "pending";
        tr.innerHTML = `<td>${r.name}</td><td>${r.task}</td><td><span class="pill ${stCls}">${r.status}</span></td><td>${r.action.slice(0, 100)}</td>`;
        agentBody.appendChild(tr);
      });
    }

    function applyState(idx, instant) {
      replayIdx = idx;
      const st = buildStateAt(events, idx);
      const lit = new Set();
      const partial = st.designLoop || st.ciLoop;
      if (st.designLoop) {
        lit.add("design");
        lit.add("design_check");
      }
      if (st.ciLoop) lit.add("ci");

      STAGES.forEach((s) => {
        paintNode(s.id, st.nodeState[s.id]);
        geom.nodes[s.id].classList.toggle("loop-lit", lit.has(s.id));
        geom.nodes[s.id].classList.toggle("dimmed", partial && !lit.has(s.id));
        renderAgentsOnNode(s.id, st.agentsOnStage[s.id].length ? st.agentsOnStage[s.id] : []);
        if (s.id === st.activeStage && st.agentsOnStage[s.id].length === 0) {
          renderAgentsOnNode(s.id, [
            { label: actorLabel(st.primaryActor), action: st.primaryAction, actor: st.primaryActor },
          ]);
        }
      });

      geom.designLoopPath.classList.toggle("on", st.designLoop);
      geom.designLoopPath.classList.toggle("fail", st.loopTravel === "design");
      geom.ciLoopPath.classList.toggle("on", st.ciLoop);
      geom.ciLoopPath.classList.toggle("fail", st.ciLoop && st.nodeState.ci.status === "fail");

      svg.querySelector('[data-counter="design"]').textContent = st.designLoop
        ? `attempt ${st.designAttempt} of ${st.designAttemptMax}`
        : "";
      svg.querySelector('[data-counter="ci"]').textContent = st.ciLoop ? `CI fix ${st.ciAttempt} of ${st.ciAttemptMax}` : "";

      animateLoop(st.designLoop ? geom.designLoopPath : st.ciLoop ? geom.ciLoopPath : null, st.designLoop || st.ciLoop);

      renderAgentTable(st.agentRows);
      if (scrub) scrub.value = String(idx);
      if (timeLine && events[idx]) {
        timeLine.textContent = `${formatTimeLine(events[idx].ts, tzId)} ${idx + 1}/${events.length}`;
      }
      if (history) {
        [...history.querySelectorAll("button")].forEach((btn, i) => btn.classList.toggle("on", i === idx));
      }
      if (hooks?.onReplayIndex) hooks.onReplayIndex(idx, events[idx], st);
    }

    function buildHistory() {
      if (!history) return;
      history.replaceChildren();
      events.forEach((e, i) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.innerHTML = `<time class="mono">${formatTimeLine(e.ts, tzId).replace(" · step", "")}</time><span>${e.detail.slice(0, 80)}</span>`;
        btn.addEventListener("click", () => {
          stopPlay();
          applyState(i, true);
          hooks?.onExplainEvent?.(e, i);
        });
        history.appendChild(btn);
      });
    }

    function stopPlay() {
      if (playTimer) {
        clearInterval(playTimer);
        playTimer = null;
      }
      if (playBtn) playBtn.textContent = "Play";
    }

    function togglePlay() {
      if (playTimer) {
        stopPlay();
        return;
      }
      if (playBtn) playBtn.textContent = "Pause";
      playTimer = setInterval(() => {
        if (replayIdx >= events.length - 1) {
          stopPlay();
          return;
        }
        applyState(replayIdx + 1, false);
      }, 700);
    }

    buildSvg();
    scrub?.addEventListener("input", () => {
      stopPlay();
      applyState(Number(scrub.value), reduce);
    });
    playBtn?.addEventListener("click", togglePlay);
    root.querySelector("[data-replay-step-back]")?.addEventListener("click", () => {
      stopPlay();
      applyState(Math.max(0, replayIdx - 1), reduce);
    });
    root.querySelector("[data-replay-step-fwd]")?.addEventListener("click", () => {
      stopPlay();
      applyState(Math.min(events.length - 1, replayIdx + 1), reduce);
    });

    return {
      setTimezone(tz) {
        tzId = tz;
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
        stopPlay();
        applyState(events.length ? 0 : 0, true);
      },
      goToIndex(i) {
        stopPlay();
        applyState(Math.max(0, Math.min(events.length - 1, i)), reduce);
      },
    };
  }

  window.FactoryPipeline = { STAGES, stageFromEvent, actorLabel, buildStateAt, init, formatTimeLine };
})();