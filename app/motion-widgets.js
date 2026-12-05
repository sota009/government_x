(() => {
  "use strict";
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const S = (x, k = 400, c = 30) => ({ x, v: 0, t: x, k, c: reduce ? 2 * Math.sqrt(k) : c });
  const step = (s, dt) => {
    const a = -s.k * (s.x - s.t) - s.c * s.v;
    s.v += a * dt;
    s.x += s.v * dt;
  };
  const comps = [];
  let last = performance.now();
  (function loop(now) {
    const dt = Math.min((now - last) / 1000, 1 / 30);
    last = now;
    for (let k = 0; k < 4; k++) comps.forEach((c) => c.frame(dt / 4));
    comps.forEach((c) => c.render());
    requestAnimationFrame(loop);
  })();
  const api = { S, step, register: (c) => comps.push(c) };

  window.MotionResident = {
    initIsland(root) {
      if (!root) return { set() {} };
      root.classList.add("cp-island");
      root.setAttribute("role", "status");
      root.innerHTML =
        '<span class="cp-island-inner on"><span class="cp-island-dot" data-dot></span><span data-txt>Live</span></span>';
      const W = api.S(148, 380, 24);
      const dot = root.querySelector("[data-dot]");
      const txt = root.querySelector("[data-txt]");
      const set = (mode, title) => {
        root.dataset.mode = mode;
        dot.className = "cp-island-dot " + (mode || "run");
        txt.textContent = title;
        W.t = mode === "run" ? 200 : 148;
      };
      api.register({
        frame(dt) {
          step(W, dt);
        },
        render() {
          root.style.width = W.x.toFixed(1) + "px";
        },
      });
      set("pass", "Live");
      return { set };
    },
  };
})();