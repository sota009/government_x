(function () {
  "use strict";

  var root = document.documentElement;
  var liveSrc = (root.getAttribute("data-gov-live-src") || "").trim();
  var resetSrc = (root.getAttribute("data-gov-live-reset") || "").trim();
  var apiBase = (root.getAttribute("data-gov-api-base") || "").trim().replace(/\/$/, "");
  var resultEl = document.getElementById("live-result");
  var island = window.MotionResident && window.MotionResident.initIsland(document.getElementById("live-island"));
  var lastPayload = null;
  var pollTimer = null;
  var pollScript = null;

  function setResult(text) {
    if (resultEl) resultEl.textContent = text || "";
  }

  function applyMcpUrl() {
    if (!apiBase) return;
    var url = apiBase + "/mcp";
    var urlInput = document.getElementById("mcp-url");
    var steps = document.getElementById("mcp-steps");
    if (urlInput) urlInput.value = url;
    if (steps) {
      steps.value =
        "1. Set the MCP server URL to " +
        url +
        " (Streamable HTTP).\n2. Add header: Authorization: Bearer <your resident token>\n3. Call list_procedures, then grant_consent (resident_confirmed: true), prepare_submission, submit_application after the resident sees the preview.";
    }
  }

  function consentLabel(status) {
    if (status === "active") return "Consent granted";
    if (status === "revoked") return "Consent revoked";
    return "";
  }

  function updateCard(proc) {
    var card = document.querySelector('[data-procedure-card="' + proc.procedure_id + '"]');
    if (!card) return;
    card.classList.remove("phase-in_progress", "phase-submitted", "phase-available", "phase-reset");
    card.classList.add("phase-" + proc.phase);
    var pill = card.querySelector("[data-status-pill]");
    if (pill) {
      pill.textContent = proc.status_label;
      pill.className = "pill" + (proc.phase === "in_progress" ? " progress" : proc.phase === "submitted" ? " done" : "");
    }
    var consent = card.querySelector("[data-consent-pill]");
    var cl = consentLabel(proc.consent_status);
    if (consent) {
      if (cl) {
        consent.hidden = false;
        consent.textContent = cl;
      } else {
        consent.hidden = true;
      }
    }
    var receipt = card.querySelector("[data-receipt]");
    if (receipt) {
      if (proc.receipt_number) {
        receipt.hidden = false;
        receipt.textContent = "Receipt " + proc.receipt_number;
      } else {
        receipt.hidden = true;
        receipt.textContent = "";
      }
    }
  }

  function applyPayload(payload) {
    lastPayload = payload;
    var name = document.getElementById("resident-name");
    var sign = document.getElementById("resident-signin");
    if (payload.resident) {
      if (name) name.textContent = payload.resident.display_name;
      if (sign) sign.textContent = payload.resident.sign_in_method;
    }
    (payload.procedures || []).forEach(updateCard);
    var active = (payload.procedures || []).find(function (p) {
      return p.phase === "in_progress" || p.phase === "submitted";
    });
    if (island) {
      if (active && active.phase === "submitted") island.set("pass", "Submitted");
      else if (active && active.phase === "in_progress") island.set("run", "In progress");
      else island.set("pass", "Live");
    }
    setResult(
      active
        ? active.status_label + (active.receipt_number ? " · " + active.receipt_number : "")
        : "Signed in — procedures update automatically when your agent uses MCP tools.",
    );
  }

  function ingestStatus(payload) {
    if (!payload || payload.error) return;
    applyPayload(payload);
  }

  window.__govStatus = ingestStatus;

  window.__govReset = function (payload) {
    if (!payload || payload.error) return;
    var cards = document.querySelectorAll("[data-procedure-card]");
    for (var i = 0; i < cards.length; i++) cards[i].classList.add("phase-reset");
    if (island) island.set("run", "Reset");
    setTimeout(function () {
      ingestStatus(payload);
      for (var j = 0; j < cards.length; j++) cards[j].classList.remove("phase-reset");
    }, 280);
  };

  function loadLive() {
    if (!liveSrc) return;
    if (pollScript && pollScript.parentNode) pollScript.parentNode.removeChild(pollScript);
    pollScript = document.createElement("script");
    pollScript.src = liveSrc + (liveSrc.indexOf("?") === -1 ? "?" : "&") + "callback=__govStatus&t=" + Date.now();
    pollScript.async = true;
    document.head.appendChild(pollScript);
  }

  function startPolling() {
    if (!liveSrc) {
      setResult("Open this app through the local serve script to enable live status.");
      return;
    }
    var resetBtn = document.getElementById("reset-demo");
    if (resetBtn) resetBtn.hidden = !resetSrc;
    loadLive();
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(loadLive, 2000);
  }

  function runReset() {
    if (!resetSrc) return;
    var s = document.createElement("script");
    s.src = resetSrc + (resetSrc.indexOf("?") === -1 ? "?" : "&") + "callback=__govReset&t=" + Date.now();
    s.async = true;
    document.head.appendChild(s);
    setResult("Resetting demo…");
  }

  document.querySelectorAll("[data-copy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var id = btn.getAttribute("data-copy");
      var el = document.getElementById(id);
      if (!el) return;
      var text = el.value || el.textContent;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).catch(function () {});
      }
    });
  });

  var resetDemo = document.getElementById("reset-demo");
  if (resetDemo) resetDemo.addEventListener("click", runReset);

  var refresh = document.getElementById("refresh-status");
  if (refresh) {
    refresh.addEventListener("click", function () {
      if (liveSrc) loadLive();
      else if (lastPayload) applyPayload(lastPayload);
      else setResult("Refresh — live updates need the local serve script.");
    });
  }

  applyMcpUrl();
  startPolling();
})();