/* ClearPath factory monitor — DesignBookmark Motion Pro behavior ports (vanilla).
   Spring stiffness/damping match Motion component defaults. No vendor prompt text. */
(() => {
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const S = (x, k = 400, c = 30) => ({
    x,
    v: 0,
    t: x,
    k,
    c: reduce ? 2 * Math.sqrt(k) : c,
  });
  const step = (s, dt) => {
    const a = -s.k * (s.x - s.t) - s.c * s.v;
    s.v += a * dt;
    s.x += s.v * dt;
  };
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

  const comps = [];
  let last = performance.now();
  (function loop(now) {
    const dt = Math.min((now - last) / 1000, 1 / 30);
    last = now;
    for (let k = 0; k < 4; k++) comps.forEach((c) => c.frame(dt / 4));
    comps.forEach((c) => c.render());
    requestAnimationFrame(loop);
  })();

  const api = { S, step, clamp, register: (c) => comps.push(c) };

  const widgets = {};

  /* —— Thinking sphere (compact WebGL port) —— */
  widgets.initThinkingSphere = (canvas) => {
    if (!canvas) return;
    const gl = canvas.getContext("webgl2", { premultipliedAlpha: true, antialias: false });
    if (!gl) {
      canvas.replaceWith(
        Object.assign(document.createElement("p"), {
          className: "sphere-fallback",
          textContent: "Factory active",
        })
      );
      return;
    }
    const N = 900;
    const vs = `#version 300 es
in vec4 a; uniform vec2 uRes; out float vA;
void main(){ vec2 c=a.xy/uRes*2.-1.; gl_Position=vec4(c.x,-c.y,0.,1.); gl_PointSize=a.z; vA=a.w; }`;
    const fs = `#version 300 es
precision highp float; in float vA; uniform vec3 uCol; out vec4 o;
void main(){ float r=length(gl_PointCoord-.5)*2.; float e=(1.-smoothstep(.85,1.,r))*vA; o=vec4(uCol*e,e); }`;
    const sh = (type, src) => {
      const s = gl.createShader(type);
      gl.shaderSource(s, src);
      gl.compileShader(s);
      return s;
    };
    const prog = gl.createProgram();
    gl.attachShader(prog, sh(gl.VERTEX_SHADER, vs));
    gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, fs));
    gl.linkProgram(prog);
    const uRes = gl.getUniformLocation(prog, "uRes");
    const uCol = gl.getUniformLocation(prog, "uCol");
    const buf = new Float32Array(N * 4);
    const vbo = gl.createBuffer();
    const bx = new Float32Array(N),
      by = new Float32Array(N),
      bz = new Float32Array(N);
    const GA = Math.PI * (3 - Math.sqrt(5));
    for (let i = 0; i < N; i++) {
      const y = 1 - (i / (N - 1)) * 2;
      const r = Math.sqrt(1 - y * y);
      const th = GA * i;
      bx[i] = Math.cos(th) * r;
      by[i] = y;
      bz[i] = Math.sin(th) * r;
    }
    let W = 0,
      H = 0,
      dpr = 1,
      t = 0,
      yaw = 0,
      yawV = reduce ? 0 : 0.35,
      label = "Run",
      energy = 1;
    const resize = () => {
      const r = canvas.getBoundingClientRect();
      if (!r.width) return;
      W = r.width;
      H = r.height;
      dpr = Math.min(2, devicePixelRatio || 1);
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
    };
    new ResizeObserver(resize).observe(canvas);
    resize();
    const state = { setRunning(on) {
      energy = on ? 1.4 : 1;
      label = on ? "Run" : "Idle";
    } };
    widgets._sphere = state;
    const draw = (dt) => {
      if (!W) return;
      t += dt;
      yaw += yawV * dt * energy;
      const cx = W / 2,
        cy = H / 2,
        R = Math.min(W, H) * 0.38,
        F = 420;
      const cyw = Math.cos(yaw),
        syw = Math.sin(yaw);
      const col = getComputedStyle(canvas).color.match(/[\d.]+/g);
      const rgb = col ? col.slice(0, 3).map((n) => +n / 255) : [0.9, 0.9, 0.92];
      for (let i = 0; i < N; i++) {
        const nz = reduce ? 0 : 0.06 * Math.sin(bx[i] * 2 + t * 1.1 + by[i]);
        const r = R * (1 + nz);
        let x = (bx[i] * cyw - bz[i] * syw) * r;
        let z = (bx[i] * syw + bz[i] * cyw) * r;
        const y = by[i] * r;
        const sc = F / (F - z);
        const sx = cx + x * sc;
        const sy = cy + y * sc;
        const front = clamp((z / R + 1) / 2, 0, 1);
        const q = i * 4;
        buf[q] = sx * dpr;
        buf[q + 1] = sy * dpr;
        buf[q + 2] = (1.2 + front * 1.4) * sc * dpr;
        buf[q + 3] = (0.2 + 0.75 * front) * clamp(energy, 0.6, 1.5);
      }
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      gl.useProgram(prog);
      gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
      gl.bufferData(gl.ARRAY_BUFFER, buf, gl.DYNAMIC_DRAW);
      const loc = gl.getAttribLocation(prog, "a");
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, 4, gl.FLOAT, false, 16, 0);
      gl.uniform2f(uRes, canvas.width, canvas.height);
      gl.uniform3f(uCol, rgb[0], rgb[1], rgb[2]);
      gl.drawArrays(gl.POINTS, 0, N);
    };
    api.register({ frame: (dt) => {}, render: () => draw(1 / 60) });
    canvas.setAttribute("aria-label", "Thinking sphere — factory running indicator");
  };

  /* —— Morph island —— */
  widgets.initMorphIsland = (root) => {
    if (!root) return;
    root.classList.add("cp-island");
    root.setAttribute("role", "status");
    root.innerHTML = `
      <div class="cp-island-inner cp-island-compact" data-s="compact">
        <span class="cp-island-dot" id="cpIslandDot"></span>
        <span class="cp-island-txt" id="cpIslandTxt">All checks passed</span>
      </div>
      <div class="cp-island-inner cp-island-wide" data-s="wide">
        <span class="cp-island-label">Live status</span>
        <strong id="cpIslandDetail">Monitoring run</strong>
      </div>`;
    const W = api.S(132, 380, 24),
      H = api.S(32, 300, 22);
    const set = (mode, title, detail) => {
      root.dataset.mode = mode;
      document.getElementById("cpIslandTxt").textContent = title;
      const d = document.getElementById("cpIslandDetail");
      if (d) d.textContent = detail || title;
      const dot = document.getElementById("cpIslandDot");
      dot.className = "cp-island-dot " + mode;
      const wide = mode === "fail" || mode === "run";
      W.t = wide ? 260 : 148;
      H.t = wide ? 52 : 32;
    };
    widgets._island = { set };
    api.register({
      frame(dt) {
        step(W, dt);
        step(H, dt);
      },
      render() {
        root.style.width = W.x.toFixed(1) + "px";
        root.style.height = H.x.toFixed(1) + "px";
        root.style.borderRadius = Math.min(H.x / 2, 16) + "px";
        root.querySelectorAll(".cp-island-inner").forEach((el) => {
          el.classList.toggle("on", el.dataset.s === root.dataset.shape || (root.dataset.shape !== "wide" && el.dataset.s === "compact"));
        });
        if (H.x > 44) root.dataset.shape = "wide";
        else root.dataset.shape = "compact";
      },
    });
    set("pass", "All checks passed", "Monitoring run");
  };

  /* —— Storage meter (gate pass ratio) —— */
  widgets.initStorageMeter = (root) => {
    if (!root) return;
    root.innerHTML = `
      <p class="meter-head">This run · checks (demo)</p>
      <p class="meter-total"><span id="meterPct">0</span><span class="meter-unit">/9 passed</span></p>
      <div class="meter-bar" id="meterBar" aria-hidden="true"></div>
      <div class="meter-legend" id="meterLegend">
        <span><i class="lg pass"></i>Passed</span><span><i class="lg fail"></i>Failed</span><span><i class="lg pending"></i>Not run</span>
      </div>`;
    const gates = window.GovDemoCopy
      ? Object.keys(window.GovDemoCopy.gates)
      : ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"];
    const segEls = gates.map((g) => {
      const el = document.createElement("i");
      el.className = "meter-seg";
      el.dataset.gate = g;
      el.dataset.state = "pending";
      root.querySelector("#meterBar").appendChild(el);
      return { gate: g, el, W: api.S(1, 260, 24), H: api.S(1, 520, 16) };
    });
    widgets._meter = {
      updateRun(states, passed) {
        document.getElementById("meterPct").textContent = String(passed);
        segEls.forEach((s, i) => {
          const st = states[i] || "pending";
          s.el.dataset.state = st;
          s.W.t = 1;
          s.H.t = st === "fail" ? 0.55 : 1;
        });
      },
    };
    api.register({
      frame(dt) {
        segEls.forEach((s) => {
          step(s.W, dt);
          step(s.H, dt);
        });
      },
      render() {
        const bar = root.querySelector("#meterBar");
        const bw = bar.clientWidth || 1;
        const total = segEls.length || 1;
        let x = 0;
        const segW = bw / total;
        segEls.forEach((s) => {
          const w = segW * clamp(s.W.x, 0.2, 1);
          s.el.style.width = Math.max(2, w - 2) + "px";
          s.el.style.transform = `translateX(${x}px) scaleY(${clamp(0.86 + 0.14 * s.H.x, 0.5, 1.1).toFixed(3)})`;
          x += w;
        });
      },
    });
  };

  /* —— File drop (fixtures) —— */
  widgets.initFileDrop = (root) => {
    if (!root) return;
    root.classList.add("cp-drop");
    root.innerHTML = `
      <button type="button" class="cp-drop-zone" id="cpDropZone" aria-label="Attach demo evidence file or press Enter">
        <span class="cp-drop-core" id="cpDropCore">
          <svg class="cp-drop-ring" viewBox="0 0 72 72"><circle class="trk" cx="36" cy="36" r="33"/><circle class="arc" id="cpDropArc" cx="36" cy="36" r="33"/></svg>
          <span class="cp-drop-up" id="cpDropUp" aria-hidden="true">↑</span>
          <span class="cp-drop-pct" id="cpDropPct" hidden>0</span>
          <span class="cp-drop-ok" id="cpDropOk" hidden>✓</span>
        </span>
        <span class="cp-drop-title" id="cpDropTitle">Attach demo evidence</span>
        <span class="cp-drop-sub" id="cpDropSub">Drop a JSON or YAML sample · synthetic only</span>
      </button>
      <input type="file" id="cpDropPick" hidden accept=".yaml,.yml,.json,.jsonl" tabindex="-1">`;
    const CIRC = 2 * Math.PI * 33;
    document.getElementById("cpDropArc").style.strokeDasharray = String(CIRC);
    const ZS = api.S(1, 380, 16),
      CS = api.S(1, 420, 14),
      G = api.S(0, 260, 21),
      K = api.S(0, 200, 26);
    let phase = "idle",
      p = 0,
      tUp = 0;
    const reset = () => {
      phase = "idle";
      p = 0;
      G.t = 0;
      K.t = 0;
      document.getElementById("cpDropTitle").textContent = "Attach demo evidence";
      document.getElementById("cpDropSub").textContent = "Drop a JSON or YAML sample · synthetic only";
      root.classList.remove("done");
    };
    const begin = (name) => {
      phase = "upload";
      p = 0;
      tUp = 0;
      G.t = 0;
      document.getElementById("cpDropTitle").textContent = "Loading " + name;
      document.getElementById("cpDropSub").textContent = "Synthetic fixtures only";
    };
    const done = () => {
      phase = "done";
      p = 1;
      G.t = 1;
      K.t = 1;
      root.classList.add("done");
      document.getElementById("cpDropTitle").textContent = "Evidence attached";
      document.getElementById("cpDropSub").textContent = "Shown in Explain artifacts";
      if (widgets._evidenceName && widgets._onEvidenceFile) widgets._onEvidenceFile(widgets._evidenceName);
      setTimeout(reset, 2800);
    };
    const zone = document.getElementById("cpDropZone");
    const pick = document.getElementById("cpDropPick");
    zone.addEventListener("click", () => pick.click());
    zone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        pick.click();
      }
    });
    pick.addEventListener("change", () => {
      const f = pick.files && pick.files[0];
      if (!f) return;
      const nm = f.name.length > 24 ? f.name.slice(0, 22) + "…" : f.name;
      widgets._evidenceName = f.name;
      begin(nm);
      pick.value = "";
    });
    zone.addEventListener("dragover", (e) => {
      e.preventDefault();
      ZS.t = 0.98;
    });
    zone.addEventListener("dragleave", () => {
      ZS.t = 1;
    });
    zone.addEventListener("drop", (e) => {
      e.preventDefault();
      ZS.t = 1;
      const f = e.dataTransfer && e.dataTransfer.files[0];
      if (f) {
        widgets._evidenceName = f.name;
        begin(f.name.length > 24 ? f.name.slice(0, 22) + "…" : f.name);
      } else begin("demo-evidence.json");
    });
    api.register({
      frame(dt) {
        if (phase === "upload") {
          tUp += dt;
          p = clamp(tUp / 1.8, 0, 1);
          if (tUp >= 1.8) done();
        }
        step(ZS, dt);
        step(CS, dt);
        step(G, dt);
        step(K, dt);
      },
      render() {
        zone.style.transform = `scale(${ZS.x.toFixed(3)})`;
        document.getElementById("cpDropCore").style.transform = `scale(${CS.x.toFixed(3)})`;
        document.getElementById("cpDropArc").style.strokeDashoffset = String(CIRC * (1 - p));
        const g = clamp(G.x, 0, 1);
        document.getElementById("cpDropCore").style.background =
          g > 0.01 ? `color-mix(in srgb, var(--pass) ${(g * 100).toFixed(0)}%, var(--raised))` : "";
        document.getElementById("cpDropPct").hidden = phase !== "upload";
        document.getElementById("cpDropPct").textContent = String(Math.round(p * 100));
        document.getElementById("cpDropOk").hidden = phase !== "done";
      },
    });
  };

  /* —— Command palette —— */
  widgets.initCommandPalette = (root, hooks) => {
    if (!root) return;
    root.innerHTML = `
      <div class="cp-pal" id="cpPal">
        <button type="button" class="cp-pal-trig" id="cpPalTrig" aria-expanded="false">
          <span>Jump</span><kbd>⌘K</kbd>
        </button>
        <div class="cp-pal-box" id="cpPalBox">
          <label class="cp-pal-q"><span class="sr-only">Command</span>
            <input id="cpPalInput" placeholder="Runs, checks, incidents…" autocomplete="off" spellcheck="false">
          </label>
          <ul class="cp-pal-res" id="cpPalRes"><span class="cp-pal-hl" id="cpPalHl"></span></ul>
        </div>
      </div>`;
    const CMDS = [
      ["Factory: what it does", "view-factory-hub", "H"],
      ["Factory: development in progress", "view-develop", "D"],
      ["Factory: deployed apps (sample)", "view-operations", "O"],
      ["Run: ward-office procedures (sample)", "run-ward-office", "0"],
      ["Run: once-only benefits", "run-once-only", "1"],
      ["Run: certificate request", "run-certificate", "2"],
      ["Run: FY2027 policy incident", "run-accountability", "3"],
      ["View: check details overview", "view-overview", "V"],
      ["View: compliance matrix", "view-compliance", "C"],
      ["View: citizen journey map", "view-journey", "J"],
      ["View: consent ledger and citizen tools", "view-agent", "M"],
      ["View: app settings file", "view-manifest", "F"],
      ["View: audit evidence pack", "view-evidence", "E"],
      ["View: task board", "view-tasks", "T"],
      ["View: agent logs", "view-logs", "L"],
      ["Explain: debug logging leak", "seed-f1_pii", ""],
      ["Explain: eligibility math mistake", "seed-f2_oracle", ""],
      ["Explain: address reused too soon", "seed-f3_reuse", ""],
      ["Explain: data crossed programs", "seed-f4_purpose", ""],
      ["Explain: auto-submit without click", "seed-f5_agent", ""],
      ["Show personal data leak failure", "gate-G1", ""],
      ["Show citizen assistant safety failure", "gate-G8", ""],
      ["Explain FY2027 food aid limits (synthetic)", "explain-f6", ""],
      ["Explain leaky public incident draft", "explain-f7", ""],
    ];
    const baseCmds = CMDS;
    let extraCmds = [];
    let rows = baseCmds.map(([name, id, key]) => {
      const li = document.createElement("li");
      li.dataset.cmd = id;
      li.innerHTML = `<span>${name}</span><kbd>${key}</kbd>`;
      return { li, name, id, y: api.S(0, 300, 26), o: api.S(1, 300, 28), shown: true };
    });
    const res = document.getElementById("cpPalRes");
    rows.forEach((r) => res.appendChild(r.li));

    function mergeExtras() {
      extraCmds.forEach(([name, id, key]) => {
        if (rows.some((r) => r.id === id)) return;
        const li = document.createElement("li");
        li.dataset.cmd = id;
        li.innerHTML = `<span>${name}</span>${key ? `<kbd>${key}</kbd>` : ""}`;
        res.appendChild(li);
        rows.push({ li, name, id, y: api.S(0, 300, 26), o: api.S(1, 300, 28), shown: true });
      });
    }
    const W = api.S(120, 300, 26),
      H = api.S(36, 280, 24),
      O = api.S(0, 300, 28),
      HY = api.S(0, 420, 30);
    let open = false,
      sel = 0;
    const pal = document.getElementById("cpPal");
    const trig = document.getElementById("cpPalTrig");
    const box = document.getElementById("cpPalBox");
    const input = document.getElementById("cpPalInput");

    function vis() {
      return rows.filter((r) => r.shown);
    }
    function layout() {
      const v = input.value.trim().toLowerCase();
      let k = 0;
      rows.forEach((r) => {
        r.shown = !v || r.name.toLowerCase().includes(v);
        if (r.shown) {
          r.y.t = k * 36;
          r.idx = k++;
        }
        r.o.t = r.shown ? 1 : 0;
      });
      sel = Math.min(sel, Math.max(0, vis().length - 1));
      HY.t = sel * 36;
    }
    function setOpen(o) {
      open = o;
      trig.setAttribute("aria-expanded", String(o));
      box.classList.toggle("on", o);
      W.t = o ? 300 : 120;
      H.t = o ? 52 + rows.filter((r) => r.shown).length * 36 + 8 : 36;
      O.t = o ? 1 : 0;
      if (!o) {
        input.value = "";
        sel = 0;
        layout();
      } else input.focus();
    }
    function run(cmd) {
      setOpen(false);
      if (hooks && hooks.onCommand) hooks.onCommand(cmd);
    }
    trig.addEventListener("click", () => setOpen(true));
    input.addEventListener("input", () => {
      sel = 0;
      layout();
    });
    input.addEventListener("keydown", (e) => {
      const n = vis().length;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        sel = (sel + 1) % Math.max(n, 1);
        HY.t = sel * 36;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        sel = (sel - 1 + n) % Math.max(n, 1);
        HY.t = sel * 36;
      }
      if (e.key === "Enter") {
        const c = vis()[sel];
        if (c) run(c.id);
      }
      if (e.key === "Escape") setOpen(false);
    });
    rows.forEach((r) => r.li.addEventListener("click", () => run(r.id)));
    document.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen(!open);
      }
    });
    layout();
    rows.forEach((r) => {
      r.y.x = r.y.t;
    });
    api.register({
      frame(dt) {
        [W, H, O, HY].forEach((s) => step(s, dt));
        rows.forEach((r) => {
          step(r.y, dt);
          step(r.o, dt);
        });
      },
      render() {
        pal.style.width = W.x.toFixed(1) + "px";
        pal.style.height = H.x.toFixed(1) + "px";
        const o = clamp(O.x, 0, 1);
        trig.style.opacity = clamp(1 - o * 2.5, 0, 1).toFixed(3);
        box.style.opacity = clamp(o * 2 - 0.6, 0, 1).toFixed(3);
        rows.forEach((r) => {
          const v = clamp(r.o.x, 0, 1);
          r.li.style.opacity = v.toFixed(3);
          r.li.style.transform = `translateY(${(r.y.x + (1 - v) * 8).toFixed(1)}px)`;
        });
        document.getElementById("cpPalHl").style.transform = `translateY(${HY.x.toFixed(1)}px)`;
      },
    });
    let attentionCmds = [];
    let attentionNodes = [];

    function clearAttention() {
      attentionNodes.forEach((n) => n.remove());
      attentionNodes = [];
    }

    function setAttention(list) {
      rows.filter((r) => r.attention).forEach((r) => r.li.remove());
      rows = rows.filter((r) => !r.attention);
      clearAttention();
      attentionCmds = list && list.length ? list : [];
      const head = document.createElement("li");
      head.className = "cp-pal-head";
      head.textContent = `Needs attention (${attentionCmds.length})`;
      res.insertBefore(head, res.firstChild);
      attentionNodes.push(head);
      let insertAfter = head;
      if (!attentionCmds.length) {
        const li = document.createElement("li");
        li.className = "cp-pal-attn cp-pal-muted";
        li.innerHTML = `<span>All clear on this run (demo)</span>`;
        head.insertAdjacentElement("afterend", li);
        attentionNodes.push(li);
        layout();
        return;
      }
      attentionCmds.forEach(([name, id]) => {
        const li = document.createElement("li");
        li.dataset.cmd = id;
        li.className = "cp-pal-attn";
        li.innerHTML = `<span>${name}</span>`;
        insertAfter.insertAdjacentElement("afterend", li);
        insertAfter = li;
        attentionNodes.push(li);
        const row = { li, name, id, y: api.S(0, 300, 26), o: api.S(1, 300, 28), shown: true, attention: true };
        rows.unshift(row);
        li.addEventListener("click", () => run(id));
      });
      layout();
    }

    widgets._palette = {
      open: () => setOpen(true),
      close: () => setOpen(false),
      setExtras(list) {
        extraCmds = list || [];
        mergeExtras();
        layout();
      },
      setAttention,
    };
  };

  widgets.initExplainDrawer = (root, hooks) => {
    if (!root) return;
    const slide = api.S(420, 380, 26);
    const shade = api.S(0, 300, 28);
    const panel = root.querySelector(".explain-panel");
    let open = false;
    let returnFocus = null;
    const focusables = () =>
      panel
        ? [...panel.querySelectorAll('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])')].filter(
            (el) => !el.hidden && el.offsetParent !== null
          )
        : [];

    const setOpen = (on) => {
      open = on;
      slide.t = on ? 0 : 420;
      shade.t = on ? 1 : 0;
      root.setAttribute("aria-hidden", on ? "false" : "true");
      document.body.classList.toggle("explain-open", on);
      if (on && hooks?.onOpen) hooks.onOpen();
      if (!on) {
        hooks?.onClose?.();
        if (returnFocus && typeof returnFocus.focus === "function") returnFocus.focus();
        returnFocus = null;
      }
    };
    const closeDrawer = () => setOpen(false);
    root.querySelector(".explain-backdrop")?.addEventListener("click", closeDrawer);
    root.querySelector("#explainClose")?.addEventListener("click", closeDrawer);
    document.addEventListener("keydown", (e) => {
      if (!open) return;
      if (e.key === "Escape") {
        e.preventDefault();
        closeDrawer();
        return;
      }
      if (e.key !== "Tab" || !panel) return;
      const items = focusables();
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    });
    widgets._explain = {
      open: (fromEl) => {
        returnFocus = fromEl || document.activeElement;
        setOpen(true);
        setTimeout(() => focusables()[0]?.focus(), 60);
      },
      close: closeDrawer,
      isOpen: () => open,
    };
    api.register({
      frame(dt) {
        step(slide, dt);
        step(shade, dt);
      },
      render() {
        root.style.transform = `translateX(${slide.x.toFixed(1)}px)`;
        const bd = root.querySelector(".explain-backdrop");
        if (bd) bd.style.opacity = shade.x.toFixed(2);
      },
    });
    slide.x = slide.t = 420;
    shade.x = shade.t = 0;
  };

  widgets.setFactoryState = (state) => {
    if (widgets._sphere) widgets._sphere.setRunning(!!state.running);
    if (widgets._meter && state.gateStates) widgets._meter.updateRun(state.gateStates, state.passed);
    if (widgets._island) {
      if (state.ready) {
        widgets._island.set("pass", "Ready to promote", `${state.passed}/${state.total} checks (demo)`);
      } else if (state.blocked) {
        const short = (state.reason || "Blocked").split(";")[0];
        widgets._island.set("fail", "Promotion blocked", short);
      } else {
        widgets._island.set("run", "Checks in progress", `${state.passed}/${state.total} passed`);
      }
    }
  };

  widgets.updateFromLog = (events, hooks) => {
    const last = events[events.length - 1];
    const running = events.some(
      (e, i) =>
        e.event === "attempt_started" &&
        !events.slice(i + 1).some((x) => x.task_id === e.task_id && x.event === "attempt_finished")
    );
    if (widgets._sphere) widgets._sphere.setRunning(running);

    const gateResults = events.filter((e) => e.event === "gate_result");
    const passes = gateResults.filter((e) => e.status === "pass").length;
    const pct = gateResults.length ? Math.round((passes / gateResults.length) * 100) : 0;
    const sizes = ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"].map((g) => {
      const latest = [...gateResults].reverse().find((e) => e.gate === g);
      if (!latest) return 0.15;
      return latest.status === "pass" ? 1 : latest.status === "fail" ? 0.45 : 0.2;
    });
    if (widgets._meter && widgets._meter.updateRun) {
      const states = ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"].map((g) => {
        const latest = [...gateResults].reverse().find((e) => e.gate === g);
        if (!latest) return "pending";
        return latest.status === "pass" ? "pass" : "fail";
      });
      const passed = states.filter((s) => s === "pass").length;
      widgets._meter.updateRun(states, passed);
    }

    let anyFail = false;
    for (const g of ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"]) {
      const byTask = new Map();
      gateResults.filter((e) => e.gate === g).forEach((e) => byTask.set(e.task_id, e));
      for (const e of byTask.values()) if (e.status === "fail") anyFail = true;
    }
    const allPass =
      ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"].every((g) => {
        const rs = gateResults.filter((e) => e.gate === g);
        return rs.length && rs[rs.length - 1].status === "pass";
      }) && gateResults.length > 0;

    if (widgets._island) {
      const detail =
        (window.GovDemoCopy && last?.detail ? window.GovDemoCopy.stripCodes(last.detail) : last?.detail) ||
        "Attempt in progress";
      if (running) widgets._island.set("run", "Workers running", detail);
      else if (anyFail && !allPass) widgets._island.set("fail", "Check failed", "Factory repair running");
      else if (allPass) widgets._island.set("pass", "All checks passed", `${pct}% of checks passed`);
      else widgets._island.set("idle", "Monitoring", events.length + " log events");
    }
    if (hooks && hooks.afterUpdate) hooks.afterUpdate({ pct, running, anyFail });
  };

  /* —— Factory board motion ports (DesignBookmark patterns, reimplemented) —— */
  widgets.createBoardMotion = () => {
    const motions = new Map();
    const register = (id, springs, render) => {
      motions.set(id, { springs, render });
    };
    const spring = (x, k = 380, c = 28) => api.S(x, k, c);
    api.register({
      frame(dt) {
        motions.forEach(({ springs }) => {
          Object.values(springs).forEach((s) => {
            if (s && typeof s.t === "number") step(s, dt);
          });
        });
      },
      render() {
        motions.forEach(({ render }) => {
          try {
            render();
          } catch (_e) {
            /* layout may not be ready on first frame */
          }
        });
      },
    });
    return {
      spring,
      track(id, springs, render) {
        register(id, springs, render);
        Object.values(springs).forEach((s) => {
          if (s) s.x = s.t;
        });
        try {
          render();
        } catch (_e) {
          /* same guard on first track paint */
        }
      },
      untrack(id) {
        motions.delete(id);
      },
    };
  };

  widgets.init = (opts) => {
    widgets.initThinkingSphere(document.getElementById(opts.thinkingSphereId));
    widgets.initMorphIsland(document.getElementById(opts.morphIslandId));
    widgets.initStorageMeter(document.getElementById(opts.storageMeterId));
    widgets.initFileDrop(document.getElementById(opts.fileDropId));
    widgets._onEvidenceFile = opts.onEvidenceFile;
    widgets.initCommandPalette(document.getElementById(opts.commandPaletteId), {
      onCommand: opts.onCommand,
    });
    widgets.initExplainDrawer(document.getElementById(opts.explainDrawerId), opts.explainHooks || {});
  };

  window.MotionDashboard = widgets;
})();