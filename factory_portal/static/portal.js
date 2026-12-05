"use strict";
// Hosted request form. It never posts anywhere: it hands the request to GitHub's official
// issue form (prefilled through the field id in the URL) in the visitor's own GitHub session.
(function (root) {
  const ID_RE = /^[a-z][a-z0-9-]{0,63}$/;
  const DRAFT_KEY = "factory-portal-draft-v1";
  const CATALOG_TIMEOUT_MS = 4000;
  const LOGIN_PREFIX = "https://github.com/login?return_to=";

  // Only ids present in the catalog, in catalog order, each once.
  function knownIds(selected, catalogIds) {
    const want = new Set(selected || []);
    const seen = new Set();
    return (catalogIds || []).filter((id) => {
      if (typeof id !== "string" || !ID_RE.test(id) || !want.has(id) || seen.has(id)) return false;
      seen.add(id);
      return true;
    });
  }

  // The request text is passed through untouched; selections go on a separate final line.
  function composeBody(text, selected, catalogIds) {
    const ids = knownIds(selected, catalogIds);
    return ids.length ? text + "\n\nCapabilities: " + ids.join(",") : text;
  }

  function issueUrl(config, body) {
    const sep = config.issueFormUrl.includes("?") ? "&" : "?";
    try {
      return config.issueFormUrl + sep + encodeURIComponent(config.field) + "=" + encodeURIComponent(body);
    } catch (_e) {
      return null; // unpaired surrogate: cannot be carried in a URL
    }
  }

  // A signed-out visitor goes through /login?return_to=<url encoded again>; that must fit as well.
  function fitsUrl(config, url) {
    return !!url && LOGIN_PREFIX.length + encodeURIComponent(url).length <= config.maxUrlChars;
  }

  function plan(config, text, selected, catalogIds) {
    const body = composeBody(text, selected, catalogIds);
    const url = issueUrl(config, body);
    return fitsUrl(config, url) ? { mode: "open", url, body } : { mode: "copy", url: config.issueFormUrl, body };
  }

  function statusLabel(status) {
    if (status === "mock") return "Mocked in demo";
    if (status === "planned") return "Planned";
    return "Ready";
  }

  function init(env) {
    const { document, config } = env;
    const $ = (id) => document.getElementById(id);
    const show = (el, on) => { el.hidden = !on; };
    let catalogIds = [];
    let catalogState = "loading"; // "loading" | "ready" | "failed"
    let draft = { text: "", capabilities: [] };

    try {
      const saved = JSON.parse(env.storage.getItem(DRAFT_KEY) || "null");
      if (saved && typeof saved.text === "string") {
        draft = { text: saved.text, capabilities: Array.isArray(saved.capabilities) ? saved.capabilities : [] };
      }
    } catch (_e) { /* no usable draft */ }

    const selected = () =>
      [...document.querySelectorAll("#capList input[type=checkbox]")].filter((el) => el.checked).map((el) => el.value);

    // A restored selection can only be sent once the catalog confirms its ids: hold the send button
    // while that is pending, and say so if the catalog cannot be read.
    const pendingChoice = () => catalogState !== "ready" && draft.capabilities.length > 0;

    function syncPicker() {
      const count = catalogState === "ready" ? selected().length : draft.capabilities.length;
      $("capSummary").textContent = "Capabilities" + (count ? " (" + count + ")" : "");
      $("submit").disabled = catalogState === "loading" && pendingChoice();
      show($("capNotice"), catalogState === "failed" && pendingChoice());
    }

    function saveDraft() {
      // Until the catalog has loaded there are no checkboxes: keep the restored selection.
      draft = { text: $("text").value, capabilities: catalogIds.length ? selected() : draft.capabilities };
      try { env.storage.setItem(DRAFT_KEY, JSON.stringify(draft)); } catch (_e) { /* private mode */ }
    }

    function onEdit() {
      saveDraft();
      syncPicker();
      show($("tooLong"), false);
      $("copyState").textContent = "";
    }

    function renderCatalog(data) {
      const caps = ((data && data.capabilities) || []).filter((c) => c && typeof c.id === "string" && ID_RE.test(c.id));
      if (!caps.length) {
        if (catalogState !== "ready") { catalogState = "failed"; syncPicker(); }
        return;
      }
      catalogState = "ready";
      catalogIds = caps.map((c) => c.id);
      const want = new Set(draft.capabilities);
      $("capList").replaceChildren(...caps.map((cap) => {
        const label = document.createElement("label");
        label.className = "cap-card";
        const input = document.createElement("input");
        input.type = "checkbox";
        input.value = cap.id;
        input.checked = want.has(cap.id);
        input.addEventListener("change", onEdit);
        const info = document.createElement("span");
        const name = document.createElement("strong");
        name.textContent = cap.name || cap.id;
        const summary = document.createElement("p");
        summary.textContent = cap.summary || "";
        const status = document.createElement("span");
        status.className = "cap-status";
        status.textContent = statusLabel(cap.status);
        info.append(name, summary, status);
        label.append(input, info);
        return label;
      }));
      show($("capPicker"), true);
      syncPicker();
    }

    function loadCatalog() {
      catalogState = "loading";
      syncPicker();
      const timeout = env.wait(CATALOG_TIMEOUT_MS).then(() => { if (catalogState === "loading") renderCatalog(null); });
      const load = env.fetch(config.catalogUrl)
        .then((r) => (r.ok ? r.json() : null))
        .then(renderCatalog)
        .catch(() => renderCatalog(null));
      return Promise.race([load, timeout]);
    }

    $("text").value = draft.text;
    $("text").addEventListener("input", onEdit);

    $("requestForm").addEventListener("submit", (event) => {
      event.preventDefault();
      const text = $("text").value;
      if (!text.trim()) { $("text").focus(); return; }
      if (catalogState === "loading" && pendingChoice()) return;
      saveDraft();
      const next = plan(config, text, selected(), catalogIds);
      if (next.mode === "open") { env.location.assign(next.url); return; }
      $("copySource").value = next.body;
      show($("copySource"), false);
      $("copyState").textContent = "";
      show($("tooLong"), true);
      $("copy").focus();
    });

    $("copy").addEventListener("click", async () => {
      const body = $("copySource").value;
      try {
        await env.clipboard.writeText(body);
        $("copyState").textContent = "Copied";
      } catch (_e) {
        // Clipboard unavailable: show the exact text, selected, for a manual copy.
        show($("copySource"), true);
        $("copySource").focus();
        $("copySource").select();
        $("copyState").textContent = "Copy the text below";
      }
    });

    $("capRetry").addEventListener("click", loadCatalog);
    return loadCatalog();
  }

  const api = { knownIds, composeBody, issueUrl, fitsUrl, plan, init, DRAFT_KEY };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root && root.document && root.FACTORY_PORTAL_CONFIG) {
    init({
      document: root.document,
      config: root.FACTORY_PORTAL_CONFIG,
      location: root.location,
      storage: { getItem: (k) => root.localStorage.getItem(k), setItem: (k, v) => root.localStorage.setItem(k, v) },
      clipboard: { writeText: (t) => root.navigator.clipboard.writeText(t) },
      fetch: (url) => root.fetch(url),
      wait: (ms) => new Promise((resolve) => root.setTimeout(resolve, ms)),
    });
  }
})(typeof window !== "undefined" ? window : null);
