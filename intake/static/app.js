"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const SAMPLE = [
    "We need a static site for a fictional Minato Hill shopping street summer festival.",
    "The home page should show the date, location, a list of about eight fictional vendors, and a schedule for the day.",
    "It should read well on a phone. No server, login, or accounts—only HTML, CSS, and a little JavaScript.",
  ].join("\n");
  const TEMPLATES = {
    "tpl-static": [
      "Build a static information site with one home page and two detail pages.",
      "Use only HTML, CSS, and a small amount of JavaScript. No sign-in or database.",
      "Done when each page has a clear heading and works at phone width without horizontal scrolling.",
    ].join("\n"),
    "tpl-form": [
      "Build a staff-facing form that collects applicant name, case number, and a short note.",
      "Show validation errors next to each field. Save nothing to a server in this demo.",
      "Done when invalid input is blocked and valid input shows a confirmation screen.",
    ].join("\n"),
    "tpl-dashboard": [
      "Build a read-only dashboard that lists ten fictional service requests with status and last update time.",
      "Use a table on wide screens and stacked cards on narrow screens.",
      "Done when filtering by status works in the browser without calling a backend.",
    ].join("\n"),
    "tpl-sample": SAMPLE,
  };

  let requestId = null;
  let created = false;
  let busy = false;
  let motion = null;

  const show = (el, on) => { el.hidden = !on; };
  const fill = (ul, items) => {
    ul.replaceChildren(...items.map((t) => { const li = document.createElement("li"); li.textContent = t; return li; }));
  };
  const setError = (msg) => { $("error").textContent = msg || ""; show($("error"), !!msg); };

  function setBusy(on, label) {
    busy = on;
    show($("busySphere"), on);
    if (label) $("busyLabel").textContent = label;
    if (motion && motion._sphere) motion._sphere.setRunning(on);
    if (motion && motion._island) {
      if (on) motion._island.set("run", "Working", label || "Processing your request");
      else if (!created && !requestId) motion._island.set("idle", "Ready", "Describe what to build");
    }
    sync();
  }

  function sync() {
    const hasDraft = !!requestId;
    const blocked = busy || !$("public_ok").checked || !$("text").value.trim();
    $("submit").disabled = blocked;
    $("submit").classList.toggle("primary", !hasDraft);
    $("format").disabled = blocked;
    $("create").classList.toggle("primary", hasDraft && !created);
    $("create").disabled = busy || !$("public_ok").checked;
    show($("preview"), hasDraft && !created);
    show($("result"), hasDraft && created);
  }

  async function post(path, payload) {
    let res;
    try {
      res = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Intake-Request": "1" },
        body: JSON.stringify(payload),
      });
    } catch (_e) {
      throw new Error("Cannot reach the intake server on this computer.");
    }
    let data = null;
    try { data = await res.json(); } catch (_e) { /* handled below */ }
    if (!res.ok || !data) {
      const code = data && data.error && data.error.code;
      throw new Error(friendlyError(code, data && data.error && data.error.message));
    }
    return data;
  }

  function friendlyError(code, fallback) {
    const map = {
      not_public: "Check the box to confirm this content is safe to publish.",
      bad_request: "Enter a development request before continuing.",
      too_short: "Write a bit more detail so the formatter can shape an issue.",
      too_long: "Shorten the request to fit the character limit.",
      secret_detected: "Remove passwords, tokens, or personal data from the text.",
      unknown_request: "Start again from Review draft first.",
      agent_timeout: "Formatting took too long. Try again in a moment.",
      agent_failed: "Formatting failed. Try again or shorten the request.",
      github_failed: "Could not create the issue. Try again later.",
      github_uncertain: "Could not confirm whether an issue was created. Try again shortly.",
    };
    if (code && map[code]) return map[code];
    return fallback || "Something went wrong. Try again.";
  }

  function showResult(data) {
    const issue = data.issue;
    const link = $("result_link");
    const ok = !issue.dry_run && /^https:\/\/github\.com\/[^\s/]+\/[^\s/]+\/issues\/\d+$/.test(issue.url || "");
    if (issue.dry_run) $("result_text").textContent = "Dry run finished. Nothing was sent to GitHub.";
    else $("result_text").textContent = data.duplicate ? "Issue already existed for this request." : "Issue created.";
    if (ok) { link.href = issue.url; link.textContent = "Open issue " + issue.number; }
    show(link, ok);
    created = true;
    if (motion && motion._island) {
      motion._island.set("pass", "Issue ready", issue.dry_run ? "Dry run only" : "Linked below");
    }
    sync();
    $("result").focus();
  }

  function showDraft(data) {
    requestId = data.request_id;
    created = false;
    $("p_title").textContent = data.title;
    fill($("p_goal"), data.sections.goal);
    fill($("p_spec"), data.sections.spec);
    fill($("p_done"), data.sections.done);
    if (motion && motion._island) motion._island.set("pass", "Draft ready", "Review before creating the issue");
    sync();
    if (data.issue) return showResult(data);
    $("p_title").focus();
    $("preview").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  async function run(label, fn) {
    if (busy) return;
    setBusy(true, label);
    setError("");
    $("state").textContent = label;
    try { await fn(); } catch (e) {
      setError(e.message);
      if (motion && motion._island) motion._island.set("fail", "Blocked", e.message.slice(0, 48));
    } finally {
      $("state").textContent = "";
      setBusy(false);
    }
  }

  function applyTemplate(text) {
    $("text").value = text;
    $("text").dispatchEvent(new Event("input"));
    $("text").focus();
  }

  function onCommand(cmd) {
    if (cmd === "tpl-sample") return applyTemplate(SAMPLE);
    if (TEMPLATES[cmd]) return applyTemplate(TEMPLATES[cmd]);
    if (cmd === "jump-request") return $("text").focus();
    if (cmd === "jump-preview" && requestId) return $("preview").scrollIntoView({ behavior: "smooth", block: "start" });
    if (cmd === "action-draft" && !$("format").disabled) return $("format").click();
  }

  function onAttachFile(text, name) {
    const prefix = $("text").value.trim() ? "\n\n--- " + name + " ---\n" : "";
    $("text").value = $("text").value + prefix + (text || "");
    $("text").dispatchEvent(new Event("input"));
    $("text").focus();
  }

  $("sample").addEventListener("click", () => applyTemplate(SAMPLE));
  $("text").addEventListener("input", () => {
    $("count").textContent = $("text").value.length + " / 4000";
    requestId = null;
    created = false;
    setError("");
    if (motion && motion._island && !busy) motion._island.set("idle", "Ready", "Describe what to build");
    sync();
  });
  $("public_ok").addEventListener("change", sync);
  $("submit").addEventListener("click", () => run("Formatting and creating issue", async () => {
    showDraft(await post("/api/submit", { text: $("text").value, public_ok: $("public_ok").checked }));
  }));
  $("format").addEventListener("click", () => run("Formatting request", async () => {
    const text = $("text").value;
    const data = await post("/api/format", { text, public_ok: $("public_ok").checked });
    if ($("text").value === text && $("public_ok").checked) showDraft(data);
  }));
  $("create").addEventListener("click", () => run("Creating issue", async () => {
    const id = requestId;
    if (!id || !$("public_ok").checked) return;
    const data = await post("/api/issues", { request_id: id });
    if (requestId === id) showResult(data);
  }));

  fetch("/api/status").then((r) => r.json()).then((s) => { show($("mode"), !!s.dry_run); }).catch(() => {});
  if (window.MotionIntake) {
    motion = window.MotionIntake;
    motion.initIntake({
      thinkingSphereId: "thinkingSphere",
      morphIslandId: "morphIsland",
      fileDropId: "fileDrop",
      commandPaletteId: "commandPalette",
      onAttachFile,
      onCommand,
    });
  }
  sync();
})();