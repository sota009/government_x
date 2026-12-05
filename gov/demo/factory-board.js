/* Mastra-inspired work board — kanban, loops, session transcript, replay (sample data). */
(() => {
  const COLUMNS = [
    { id: "intake", label: "Intake" },
    { id: "plan", label: "Plan" },
    { id: "design", label: "Design" },
    { id: "build", label: "Build" },
    { id: "checks", label: "Checks" },
    { id: "ci", label: "CI before merge" },
    { id: "merged", label: "Merged" },
    { id: "deployed", label: "Deployed" },
  ];
  const COL_INDEX = Object.fromEntries(COLUMNS.map((c, i) => [c.id, i]));
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;

  function stageFromEvent(e) {
    if (e.event === "task_created") {
      if (e.stage && e.stage !== "request") return e.stage;
      return "request";
    }
    if (e.stage === "request") return "request";
    if (e.event === "design_review") return "design_check";
    if (e.event === "ci_result") return "ci";
    if (e.event === "gate_result") return "gov_check";
    if (e.event === "deploy") {
      if (/production/i.test(e.detail)) return "production";
      if (/merge/i.test(e.detail)) return "merge";
      return "deploy_dev";
    }
    if (e.stage) return e.stage;
    if (e.event === "attempt_started" || e.event === "attempt_finished") {
      if (String(e.actor).startsWith("repair:design")) return "design";
      if (String(e.actor).startsWith("repair:ci")) return "build";
      return e.stage || "build";
    }
    return "plan";
  }

  function actorLabel(actor) {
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
    if (actor?.startsWith("worker:")) return "Factory worker";
    if (actor?.startsWith("repair:")) return "Repair agent";
    return (actor || "Agent").replace(/_/g, " ");
  }

  function columnFromStage(stage, ctx) {
    const le = ctx.lastEvent;
    if (ctx.ciLoop && le?.pipeline_loop === "ci_repair" && le.event === "attempt_started") return "build";
    if (le?.event === "ci_result" && le.status === "fail") return "ci";
    if (ctx.designLoop && le?.event === "attempt_started" && le.stage === "design" && le.attempt >= 2) return "design";
    if (le?.event === "design_review" && le.status === "fail") return "design";
    if (stage === "request") return "intake";
    if (stage === "plan") return "plan";
    if (stage === "design") return "design";
    if (stage === "build") return "build";
    if (stage === "design_check" || stage === "gov_check") return "checks";
    if (stage === "ci") return "ci";
    if (stage === "merge") return "merged";
    if (stage === "deploy_dev" || stage === "production") return "deployed";
    return "plan";
  }

  const CARD_TITLES = {
    task_ward_manifest: "Ward-office procedures app",
    task_ward_prescan: "Reuse & consent pre-scan",
  };

  function taskCardTitle(taskId, _slice) {
    if (CARD_TITLES[taskId]) return CARD_TITLES[taskId];
    if (taskId.startsWith("lane_")) return "Agent task";
    if (taskId.includes("manifest")) return "Ward-office procedures app";
    if (taskId.includes("prescan")) return "Reuse & consent pre-scan";
    const short = taskId.replace(/^task_/, "").replace(/_/g, " ");
    return short.length > 40 ? `${short.slice(0, 38)}…` : short;
  }

  function replayTask(slice, taskId, global) {
    let designLoop = false;
    let ciLoop = false;
    let govFail = false;
    let designAttempt = 1;
    const designAttemptMax = 3;
    let ciAttempt = 1;
    const ciAttemptMax = 2;
    let failReason = "";
    let cardStatus = "active";
    const openAttempts = new Map();
  const taskEvents = slice.filter((e) => e.task_id === taskId);

    taskEvents.forEach((e) => {
      if (e.pipeline_loop === "design_repair") designLoop = true;
      if (e.pipeline_loop === "ci_repair") ciLoop = true;

      const tool =
        e.event === "gate_result"
          ? `Government check ${e.gate}`
          : e.event === "design_review"
            ? "Design review"
            : e.event === "ci_result"
              ? "CI pipeline"
              : e.event === "deploy"
                ? "Release"
                : "Factory step";

      if (e.event === "attempt_started") {
        openAttempts.set(e.actor, { attempt: e.attempt, action: e.detail, task: e.task_id, stage: e.stage });
        cardStatus = e.actor.startsWith("repair:") ? "repairing" : "active";
        if (e.attempt >= 2 && e.stage === "design") designAttempt = e.attempt;
      }
      if (e.event === "attempt_finished") {
        const o = openAttempts.get(e.actor);
        if (o && o.attempt === e.attempt) openAttempts.delete(e.actor);
      }
      if (e.event === "design_review") {
        if (e.status === "fail") {
          designLoop = true;
          designAttempt = 2;
          failReason = e.detail.slice(0, 200);
          cardStatus = "failed";
        } else {
          designLoop = false;
          failReason = "";
          cardStatus = "active";
        }
        openAttempts.set(e.actor, { attempt: 1, action: e.detail, task: e.task_id, stage: "design_check" });
      }
      if (e.event === "ci_result") {
        if (e.status === "fail") {
          ciLoop = true;
          ciAttempt = 1;
          failReason = e.detail.slice(0, 200);
          cardStatus = "failed";
        } else {
          ciLoop = false;
          failReason = "";
          cardStatus = "done";
        }
      }
      if (e.event === "gate_result" && e.status === "fail") {
        govFail = true;
        failReason = e.detail.slice(0, 200);
        cardStatus = "failed";
      }
      if (e.event === "gate_result" && e.status === "pass") govFail = false;
      if (e.event === "deploy" && /production/i.test(e.detail)) cardStatus = "done";
    });

    const lastEvent = taskEvents[taskEvents.length - 1];
    const stage = lastEvent ? stageFromEvent(lastEvent) : "request";
    const ctx = { designLoop, ciLoop, lastEvent };
    const column = columnFromStage(stage, ctx);
    const agents = [];
    openAttempts.forEach((o, actor) => {
      agents.push({ actor, name: actorLabel(actor), action: o.action });
    });
    if (!agents.length && lastEvent) {
      agents.push({ actor: lastEvent.actor, name: actorLabel(lastEvent.actor), action: lastEvent.detail });
    }

    return {
      taskId,
      column,
      cardStatus,
      failReason,
      designLoop,
      ciLoop,
      govFail,
      designAttempt,
      designAttemptMax,
      ciAttempt,
      ciAttemptMax,
      agents,
      openAttempts,
      lastEvent,
    };
  }

  function buildBoardState(events, endIndex) {
    const slice = events.slice(0, endIndex + 1);
    const transcript = [];
    slice.forEach((e, i) => {
      const tool =
        e.event === "gate_result"
          ? `Government check ${e.gate}`
          : e.event === "design_review"
            ? "Design review"
            : e.event === "ci_result"
              ? "CI pipeline"
              : e.event === "deploy"
                ? "Release"
                : "Factory step";
      transcript.push({
        idx: i,
        ts: e.ts,
        actor: actorLabel(e.actor),
        detail: e.detail,
        status: e.status || "ok",
        tool,
        event: e,
      });
    });

    const taskIds = [...new Set(slice.map((e) => e.task_id))];
    const primaryId =
      taskIds.find((id) => id.includes("manifest")) || taskIds.find((id) => slice.some((e) => e.task_id === id && e.event === "task_created")) || taskIds[0];

    const primary = replayTask(slice, primaryId, {});
    const loopKind =
      primary.designLoop &&
      ((primary.lastEvent?.event === "design_review" && primary.lastEvent.status === "fail") ||
        primary.lastEvent?.pipeline_loop === "design_repair")
        ? "design"
        : primary.ciLoop
          ? "ci"
          : primary.govFail && primary.lastEvent?.event === "gate_result"
            ? "gov"
            : "";

    const cards = [];
    taskIds.forEach((tid) => {
      const st = replayTask(slice, tid, {});
      if (!st.lastEvent) return;
      const status =
        st.cardStatus === "failed"
          ? "failed"
          : st.cardStatus === "done"
            ? "done"
            : st.cardStatus === "repairing"
              ? "repairing"
              : "active";
      const openCount = st.openAttempts?.size || 0;
      const isPrescan = tid.includes("prescan");
      const finishedOnly =
        !isPrescan && tid !== primaryId && !openCount && st.lastEvent?.event === "attempt_finished";
      if (finishedOnly) return;

      cards.push({
        id: tid,
        title: taskCardTitle(tid, slice),
        column: st.column,
        status,
        failReason: st.failReason,
        attempt:
          st.designLoop && (status === "failed" || st.designAttempt >= 2)
            ? st.designAttempt
            : st.ciLoop
              ? st.ciAttempt
              : 0,
        attemptMax: st.designLoop ? st.designAttemptMax : st.ciLoop ? st.ciAttemptMax : 0,
        agents: st.agents,
        row: 0,
      });
    });
    const rowInCol = {};
    cards.forEach((c) => {
      const ci = COL_INDEX[c.column] ?? 0;
      c.row = rowInCol[ci] = (rowInCol[ci] || 0);
      rowInCol[ci] += 1;
    });

    // Fallback: any concurrent open attempt on another column becomes its own card
    const openByActor = new Map();
    slice.forEach((e) => {
      if (e.event === "attempt_started") openByActor.set(e.actor, e);
      if (e.event === "attempt_finished") {
        const o = openByActor.get(e.actor);
        if (o && o.attempt === e.attempt) openByActor.delete(e.actor);
      }
    });
    openByActor.forEach((e, actor) => {
      if (cards.some((c) => c.agents.some((a) => a.actor === actor))) return;
      const col = columnFromStage(e.stage || stageFromEvent(e), { designLoop: primary.designLoop, ciLoop: primary.ciLoop, lastEvent: e });
      cards.push({
        id: `lane_${actor}`,
        title: actorLabel(actor),
        column: col,
        status: actor.startsWith("repair:") ? "repairing" : "active",
        failReason: "",
        attempt: e.attempt || 0,
        attemptMax: 0,
        agents: [{ actor, name: actorLabel(actor), action: e.detail.slice(0, 64) }],
      });
    });

    return {
      column: primary.column,
      cardStatus: primary.cardStatus,
      failReason: primary.failReason,
      designLoop: primary.designLoop,
      ciLoop: primary.ciLoop,
      govFail: primary.govFail,
      loopKind,
      designAttempt: primary.designAttempt,
      designAttemptMax: primary.designAttemptMax,
      ciAttempt: primary.ciAttempt,
      ciAttemptMax: primary.ciAttemptMax,
      agents: primary.agents,
      transcript,
      lastEvent: slice[slice.length - 1],
      cards,
    };
  }

  function tzAbbr(tzId, d) {
    if (tzId === "Asia/Tokyo") return "JST";
    return (
      new Intl.DateTimeFormat("en-US", { timeZone: tzId, timeZoneName: "short" })
        .formatToParts(d)
        .find((p) => p.type === "timeZoneName")?.value || tzId
    );
  }

  function formatLocal(iso, tzId) {
    const d = new Date(iso);
    const loc = d.toLocaleString("en-US", { timeZone: tzId, dateStyle: "medium", timeStyle: "short" });
    return `${loc} ${tzAbbr(tzId, d)}`;
  }

  function formatUtcHover(iso) {
    return new Date(iso).toISOString().replace("T", " ").slice(0, 19) + " UTC";
  }

  function init(root, hooks) {
    if (!root) return null;
    const board = root.querySelector("[data-kanban-board]");
    const stripSvg = root.querySelector("[data-stage-strip-svg]");
    const sessionPanel =
      root.parentElement?.querySelector("[data-session-panel]") || document.querySelector("[data-session-panel]");
    const sessionBody =
      sessionPanel?.querySelector("[data-session-body]") || document.querySelector("[data-session-body]");
    const scrubWrap = root.querySelector("[data-motion-scrub]");
    const scrubInput = root.querySelector("[data-replay-scrub]");
    const scrubThumb = root.querySelector("[data-scrub-thumb]");
    const scrubFill = root.querySelector("[data-scrub-fill]");
    const playBtn = root.querySelector("[data-replay-play]");
    const timeLabel = root.querySelector("[data-replay-label]");
    const historyList = root.querySelector("[data-replay-history]");

    const motion = window.MotionDashboard?.createBoardMotion?.();
    const sessionSlide = motion ? motion.spring(480, 340, 26) : null;
    const sessionShade = motion ? motion.spring(0, 300, 28) : null;
    const loopDash = motion ? motion.spring(0, 200, 22) : null;
    const badgePop = motion ? motion.spring(1, 420, 30) : null;

    let events = [];
    let replayIdx = 0;
    let playTimer = null;
    let tzId = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    let sessionOpen = false;
    let prevColumn = "intake";
    let primaryCardId = "task_ward_manifest";
    const cardSprings = new Map();

    function syncColumnHeights() {
      const wrap = root.querySelector("[data-kanban-wrap]");
      if (wrap) {
        const fits = wrap.scrollWidth <= wrap.clientWidth + 2;
        wrap.classList.toggle("kanban-board-wrap--fits", fits);
        const hint = wrap.querySelector("[data-kanban-scroll-hint]");
        if (hint) hint.hidden = fits;
      }
    }

    function columnBody(colId) {
      return root.querySelector(`[data-col="${colId}"] .kanban-col-body`);
    }

    function ensureCard(card) {
      let el = root.querySelector(`[data-card-id="${card.id}"]`);
      if (!el) {
        el = document.createElement("article");
        el.className = "work-item-card";
        el.dataset.cardId = card.id;
        el.tabIndex = 0;
        el.innerHTML = `<header><h4 class="wi-title"></h4><span class="wi-badge pill pending">active</span></header>
          <p class="wi-fail" hidden></p>
          <div class="wi-agent"><span class="wi-avatar"></span><span class="wi-action"></span></div>
          <span class="wi-attempt" hidden></span>`;
        el.addEventListener("click", () => openSession(card.id));
        el.addEventListener("keydown", (e) => {
          if (e.key === "Enter") openSession(card.id);
        });
        if (motion) {
          cardSprings.set(card.id, { el, s: motion.spring(1, 400, 28) });
        }
      }
      return el;
    }

    function paintCard(card, animate) {
      const el = ensureCard(card);
      el.querySelector(".wi-title").textContent = card.title;
      const badge = el.querySelector(".wi-badge");
      const fail = el.querySelector(".wi-fail");
      const attempt = el.querySelector(".wi-attempt");
      const statusCls =
        card.status === "failed" ? "fail" : card.status === "done" ? "pass" : card.status === "repairing" ? "repair" : "pending";
      badge.className = `wi-badge pill ${statusCls}`;
      badge.textContent = card.status === "failed" ? "failed" : card.status === "done" ? "done" : card.status === "repairing" ? "repairing" : "in progress";
      fail.hidden = !card.failReason;
      fail.textContent = card.failReason || "";
      attempt.hidden = !(card.attempt >= 2 || (card.attempt && card.status === "failed"));
      attempt.textContent = card.attempt ? `attempt ${card.attempt} of ${card.attemptMax}` : "";
      const agentRow = el.querySelector(".wi-agent");
      const ag = card.agents[0];
      if (ag && !card.failReason) {
        agentRow.hidden = false;
        el.querySelector(".wi-avatar").textContent = ag.name.slice(0, 1);
        el.querySelector(".wi-action").textContent = ag.action;
      } else {
        agentRow.hidden = true;
      }
      el.classList.toggle("wi-failed", card.status === "failed");

      const body = columnBody(card.column);
      if (body && el.parentElement !== body) body.appendChild(el);

      const springs = cardSprings.get(card.id);
      if (springs && motion && animate && !reduce) {
        springs.s.t = 0.96;
        springs.s.x = 1;
        el.style.transform = `scale(${springs.s.x})`;
      } else {
        el.style.transform = "";
      }
      if (badgePop && animate) badgePop.t = 1.12;
    }

    function renderCards(st, animate) {
      COLUMNS.forEach((c) => {
        const body = columnBody(c.id);
        if (body) body.replaceChildren();
      });
      st.cards.forEach((c) => paintCard(c, animate));
      requestAnimationFrame(() => syncColumnHeights());
      root.querySelectorAll("[data-card-id]").forEach((el) => {
        const id = el.dataset.cardId;
        if (!st.cards.some((c) => c.id === id)) {
          motion?.untrack(id);
          cardSprings.delete(id);
          el.remove();
        }
      });
      prevColumn = st.column;
    }

    function paintStrip(st) {
      if (!stripSvg) return;
      const paths = stripSvg.querySelectorAll("[data-loop-path]");
      paths.forEach((p) => {
        p.classList.toggle("on", p.dataset.loop === st.loopKind);
      });
      const label = stripSvg.querySelector("[data-loop-label]");
      if (label) {
        if (st.loopKind === "design") label.textContent = `Design loop · attempt ${st.designAttempt} of ${st.designAttemptMax}`;
        else if (st.loopKind === "ci") label.textContent = `CI fix loop · ${st.ciAttempt} of ${st.ciAttemptMax}`;
        else if (st.loopKind === "gov") label.textContent = "Government check repair";
        else label.textContent = "";
      }
      if (loopDash && st.loopKind) loopDash.t = 1;
      else if (loopDash) loopDash.t = 0;
      COLUMNS.forEach((c, i) => {
        const dot = stripSvg.querySelector(`[data-strip-dot="${c.id}"]`);
        if (dot) {
          const ci = COL_INDEX[st.column];
          dot.classList.toggle("on", i === ci);
          dot.classList.toggle("done", i < ci);
          dot.classList.toggle("loop", st.loopKind && (st.loopKind === "design" ? i <= COL_INDEX.checks && i >= COL_INDEX.design : st.loopKind === "ci" ? i <= COL_INDEX.ci && i >= COL_INDEX.build : i === COL_INDEX.checks));
        }
      });
    }

    function openSession(cardId) {
      window.MotionDashboard?._explain?.close?.();
      sessionOpen = true;
      if (sessionSlide) {
        sessionSlide.t = 0;
        sessionSlide.x = 0;
      }
      if (sessionShade) {
        sessionShade.t = 1;
        sessionShade.x = 1;
      }
      sessionPanel?.removeAttribute("hidden");
      sessionPanel?.setAttribute("aria-hidden", "false");
      renderSession(cardId);
    }

    function closeSession() {
      sessionOpen = false;
      if (sessionSlide) {
        sessionSlide.t = 480;
        sessionSlide.v = 0;
      }
      if (sessionShade) {
        sessionShade.t = 0;
        sessionShade.v = 0;
      }
      setTimeout(() => {
        if (!sessionOpen) {
          sessionPanel?.setAttribute("hidden", "");
          sessionPanel?.setAttribute("aria-hidden", "true");
        }
      }, reduce ? 0 : 280);
    }

    function renderSession(cardId) {
      if (!sessionBody) return;
      const st = buildBoardState(events, replayIdx);
      sessionBody.replaceChildren();
      st.transcript.forEach((row, i) => {
        const li = document.createElement("li");
        li.className = "session-step" + (i === replayIdx ? " on" : "");
        li.dataset.motionRow = String(i);
        li.innerHTML = `<time title="${formatUtcHover(row.ts)}">${formatLocal(row.ts, tzId)}</time>
          <div><strong>${row.actor}</strong> <span class="mono">${row.tool}</span>
          <p>${row.detail.slice(0, 160)}</p>
          <button type="button" class="btn-explain linkish" data-explain-idx="${row.idx}">Explain this step</button></div>`;
        li.querySelector("[data-explain-idx]")?.addEventListener("click", (e) => {
          e.stopPropagation();
          hooks?.onExplainEvent?.(row.event, row.idx);
        });
        sessionBody.appendChild(li);
      });
    }

    const sessionSheet = sessionPanel?.querySelector(".session-sheet");
    if (motion && sessionPanel && sessionSheet) {
      motion.track("session-panel", { slide: sessionSlide, shade: sessionShade }, () => {
        const x = sessionOpen ? 0 : sessionSlide.x;
        sessionSheet.style.transform = `translateX(${x.toFixed(1)}px)`;
        const bd = sessionPanel.querySelector(".session-backdrop");
        if (bd) bd.style.opacity = sessionOpen ? clampShade(sessionShade.x) : clampShade(sessionShade.x);
      });
    }
    if (motion && stripSvg && loopDash) {
      motion.track("loop-dash", { dash: loopDash }, () => {
        const off = 24 * (1 - loopDash.x);
        stripSvg.querySelectorAll("[data-loop-path].on").forEach((p) => {
          p.style.strokeDashoffset = String(off);
        });
      });
    }
    if (motion && badgePop) {
      motion.track("badge-pop", { b: badgePop }, () => {
        document.querySelectorAll(".wi-badge").forEach((b) => {
          b.style.transform = `scale(${badgePop.x.toFixed(3)})`;
        });
        if (Math.abs(badgePop.x - 1) < 0.01) badgePop.t = 1;
      });
    }

    function clampShade(v) {
      return Math.max(0, Math.min(1, v)).toFixed(2);
    }

    function buildHistory() {
      if (!historyList) return;
      historyList.replaceChildren();
      events.forEach((e, i) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "replay-event";
        btn.title = formatUtcHover(e.ts);
        btn.innerHTML = `<time>${formatLocal(e.ts, tzId)}</time><span>${e.detail.slice(0, 70)}</span>`;
        btn.addEventListener("click", () => {
          stopPlay();
          applyState(i, true);
        });
        historyList.appendChild(btn);
      });
    }

    function syncScrub(idx) {
      const max = Math.max(0, events.length - 1);
      const p = max ? idx / max : 0;
      if (scrubInput) scrubInput.value = String(idx);
      if (scrubFill) scrubFill.style.width = `${(p * 100).toFixed(1)}%`;
      if (scrubThumb) scrubThumb.style.left = `${(p * 100).toFixed(1)}%`;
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
      }, 750);
    }

    function applyState(idx, instant) {
      replayIdx = idx;
      const st = buildBoardState(events, idx);
      primaryCardId = st.cards[0]?.id || primaryCardId;
      const moved = st.column !== prevColumn;
      renderCards(st, moved && !instant);
      paintStrip(st);
      syncScrub(idx);
      if (timeLabel && events[idx]) {
        timeLabel.textContent = `${formatLocal(events[idx].ts, tzId)} · step ${idx + 1} / ${events.length}`;
      }
      historyList?.querySelectorAll(".replay-event").forEach((b, i) => b.classList.toggle("on", i === idx));
      if (sessionOpen) renderSession(primaryCardId);
      hooks?.onReplayIndex?.(idx, events[idx], st);
    }

    root.querySelector("[data-session-close]")?.addEventListener("click", closeSession);
    sessionPanel?.querySelector(".session-backdrop")?.addEventListener("click", closeSession);
    playBtn?.addEventListener("click", togglePlay);
    scrubInput?.addEventListener("input", () => {
      stopPlay();
      applyState(Number(scrubInput.value), reduce);
    });
    const kanbanWrap = root.querySelector("[data-kanban-wrap]");
    if (kanbanWrap && typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(() => {
        if (events.length) syncColumnHeights();
      });
      ro.observe(kanbanWrap);
    }
    root.querySelector("[data-replay-step-back]")?.addEventListener("click", () => {
      stopPlay();
      applyState(Math.max(0, replayIdx - 1), reduce);
    });
    root.querySelector("[data-replay-step-fwd]")?.addEventListener("click", () => {
      stopPlay();
      applyState(Math.min(events.length - 1, replayIdx + 1), reduce);
    });

    if (sessionSlide) {
      sessionSlide.x = sessionSlide.t = 480;
      sessionShade.x = sessionShade.t = 0;
    }

    return {
      setTimezone(tz) {
        tzId = tz;
        buildHistory();
        applyState(replayIdx, true);
      },
      setEvents(runEvents) {
        events = runEvents.slice();
        if (scrubInput) {
          scrubInput.min = "0";
          scrubInput.max = String(Math.max(0, events.length - 1));
        }
        buildHistory();
        stopPlay();
        applyState(0, true);
      },
      goToIndex(i, instant) {
        stopPlay();
        applyState(Math.max(0, Math.min(events.length - 1, i)), instant ?? reduce);
      },
      openSession() {
        openSession(primaryCardId || "task_ward_manifest");
      },
      dismissSession() {
        sessionOpen = false;
        if (sessionSlide) {
          sessionSlide.t = 480;
          sessionSlide.x = 480;
          sessionSlide.v = 0;
        }
        if (sessionShade) {
          sessionShade.t = 0;
          sessionShade.x = 0;
          sessionShade.v = 0;
        }
        sessionPanel?.setAttribute("hidden", "");
        sessionPanel?.setAttribute("aria-hidden", "true");
      },
    };
  }

  window.FactoryBoard = { COLUMNS, buildBoardState, stageFromEvent, actorLabel, init };
  window.FactoryPipeline = { init: (root, hooks) => FactoryBoard.init(root, hooks) };
})();