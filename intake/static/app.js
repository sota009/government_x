"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const SAMPLE = "Show a list of what to bring when applying for a copy of a resident record";
  const WARD_CAPS = [
    "identity-link",
    "resident-prefill",
    "address-change-sync",
    "consent-ledger",
    "citizen-agent-mcp",
    "e-signature",
  ];
  const WARD_TEXT =
    "Ward-office procedures app: residents stop handwriting the same forms and waiting at counters. " +
    "Verified data should flow across procedures and after a move. A resident's personal assistant " +
    "should be able to file through guarded MCP tools when the ward enables it.";
  const TEMPLATES = {
    "tpl-static": "A page that lists the documents and counters needed for moving procedures",
    "tpl-form": "A form to request bulky waste collection",
    "tpl-dashboard": "A list view to check the processing status of applications",
    "tpl-sample": SAMPLE,
    "tpl-ward": WARD_TEXT,
  };

  let requestId = null;
  let created = false;
  let busy = false;
  let motion = null;
  let catalog = { capabilities: [] };

  const show = (el, on) => { el.hidden = !on; };
  const fill = (ul, items) => {
    ul.replaceChildren(...items.map((t) => { const li = document.createElement("li"); li.textContent = t; return li; }));
  };
  const setError = (msg) => { $("error").textContent = msg || ""; show($("error"), !!msg); };

  function statusLabel(status) {
    if (status === "mock") return "Mocked in demo";
    if (status === "planned") return "Planned";
    return "Ready";
  }

  function selectedCapabilityIds() {
    return [...document.querySelectorAll("#capList input[type=checkbox]:checked")].map((el) => el.value);
  }

  function setSelectedCapabilities(ids) {
    const want = new Set(ids || []);
    document.querySelectorAll("#capList input[type=checkbox]").forEach((el) => {
      el.checked = want.has(el.value);
    });
    updateChecksPreview();
  }

  function updateChecksPreview() {
    const preview = $("capChecksPreview");
    const ids = selectedCapabilityIds();
    if (!ids.length) {
      show(preview, false);
      preview.textContent = "";
      return;
    }
    const lines = [];
    ids.forEach((id) => {
      const cap = catalog.capabilities.find((c) => c.id === id);
      if (!cap) return;
      (cap.checks || []).forEach((ch) => {
        lines.push(`${cap.name}: ${ch.name}`);
      });
    });
    preview.textContent = lines.length
      ? `Automatic checks for this request: ${lines.join("; ")}.`
      : "";
    show(preview, !!lines.length);
  }

  function renderCatalog(data) {
    catalog = data || { capabilities: [] };
    const root = $("capList");
    root.replaceChildren();
    catalog.capabilities.forEach((cap) => {
      const label = document.createElement("label");
      label.className = "cap-card";
      const checks = (cap.checks || [])
        .map((ch) => `<li>${ch.name}</li>`)
        .join("");
      label.innerHTML = `
        <input type="checkbox" value="${cap.id}" />
        <span>
          <strong>${cap.name}</strong>
          <p>${cap.summary}</p>
          <span class="cap-status">${statusLabel(cap.status)}</span>
          ${checks ? `<ul class="cap-checks">${checks}</ul>` : ""}
        </span>`;
      label.querySelector("input").addEventListener("change", () => {
        requestId = null;
        created = false;
        sync();
        updateChecksPreview();
      });
      root.appendChild(label);
    });
    updateChecksPreview();
  }

  function payloadBase() {
    return {
      text: $("text").value,
      public_ok: $("public_ok").checked,
      capabilities: selectedCapabilityIds(),
    };
  }

  function setBusy(on, label) {
    busy = on;
    show($("busySphere"), on);
    if (label) $("busyLabel").textContent = label;
    if (motion && motion._sphere) motion._sphere.setRunning(on);
    if (motion && motion._island) {
      if (on) motion._island.set("run", "Working", label || "Working");
      else if (!created && !requestId) motion._island.set("idle", "Waiting for input");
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
      throw new Error("Cannot reach the server.");
    }
    let data = null;
    try { data = await res.json(); } catch (_e) { /* handled below */ }
    if (!res.ok || !data) throw new Error((data && data.error && data.error.message) || "An error occurred.");
    return data;
  }

  function showResult(data) {
    const issue = data.issue;
    const link = $("result_link");
    const ok = !issue.dry_run && /^https:\/\/github\.com\/[^\s/]+\/[^\s/]+\/issues\/\d+$/.test(issue.url || "");
    if (issue.dry_run) $("result_text").textContent = "Dry run complete; nothing was sent to GitHub";
    else $("result_text").textContent = data.duplicate ? "Already created" : "Created";
    if (ok) { link.href = issue.url; link.textContent = "Issue #" + issue.number; }
    show(link, ok);
    created = true;
    if (motion && motion._island) {
      motion._island.set("pass", issue.dry_run ? "Dry run complete" : data.duplicate ? "Already created" : "Created");
    }
    sync();
    $("result").focus();
  }

  function showCapabilityPreview(ids) {
    const wrap = $("p_capabilities");
    const ul = $("p_cap_list");
    if (!ids || !ids.length) {
      show(wrap, false);
      ul.replaceChildren();
      return;
    }
    const items = ids.map((id) => {
      const cap = catalog.capabilities.find((c) => c.id === id);
      return cap ? `${cap.name} (${statusLabel(cap.status)})` : id;
    });
    fill(ul, items);
    show(wrap, true);
  }

  function showDraft(data) {
    requestId = data.request_id;
    created = false;
    $("p_title").textContent = data.title;
    fill($("p_goal"), data.sections.goal);
    fill($("p_spec"), data.sections.spec);
    fill($("p_done"), data.sections.done);
    if (data.capabilities) setSelectedCapabilities(data.capabilities);
    showCapabilityPreview(data.capabilities || []);
    if (motion && motion._island) motion._island.set("pass", "Draft");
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
      if (motion && motion._island) motion._island.set("fail", "Error", e.message.slice(0, 48));
    } finally {
      $("state").textContent = "";
      setBusy(false);
    }
  }

  function applyTemplate(text, caps) {
    $("text").value = text;
    $("text").dispatchEvent(new Event("input"));
    if (caps) setSelectedCapabilities(caps);
    $("text").focus();
  }

  function onCommand(cmd) {
    if (cmd === "tpl-ward") return applyTemplate(WARD_TEXT, WARD_CAPS);
    if (TEMPLATES[cmd]) return applyTemplate(TEMPLATES[cmd]);
    if (cmd === "jump-request") return $("text").focus();
    if (cmd === "jump-capabilities") return $("capPicker").scrollIntoView({ behavior: "smooth", block: "start" });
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
  $("wardExample").addEventListener("click", () => applyTemplate(WARD_TEXT, WARD_CAPS));
  $("text").addEventListener("input", () => {
    $("count").textContent = $("text").value.length + " / 4000";
    requestId = null;
    created = false;
    setError("");
    if (motion && motion._island && !busy) motion._island.set("idle", "Waiting for input");
    sync();
  });
  $("public_ok").addEventListener("change", sync);
  $("submit").addEventListener("click", () => run("Formatting and creating the issue…", async () => {
    showDraft(await post("/api/submit", payloadBase()));
  }));
  $("format").addEventListener("click", () => run("Formatting…", async () => {
    const payload = payloadBase();
    const data = await post("/api/format", payload);
    if ($("text").value === payload.text && $("public_ok").checked) showDraft(data);
  }));
  $("create").addEventListener("click", () => run("Creating the issue…", async () => {
    const id = requestId;
    if (!id || !$("public_ok").checked) return;
    const data = await post("/api/issues", { request_id: id });
    if (requestId === id) showResult(data);
  }));

  fetch("/api/status").then((r) => r.json()).then((s) => { show($("mode"), !!s.dry_run); }).catch(() => {});
  fetch("/api/capabilities")
    .then((r) => r.json())
    .then((data) => renderCatalog(data))
    .catch(() => renderCatalog({ capabilities: [] }));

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
    motion._palette?.setExtras([
      ["Ward-office procedures app", "tpl-ward", "W"],
      ["Government capabilities", "jump-capabilities", ""],
    ]);
  }
  sync();
})();