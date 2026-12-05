/* Plain-English labels for judges (no bare G/F codes in UI). Internal ids stay in data-gate etc. */
(() => {
  const gates = {
    G1: {
      name: "Personal data leak check",
      summary:
        "Makes sure residents' names, addresses, and ID numbers never appear in logs or public pages.",
    },
    G2: {
      name: "Eligibility policy test",
      summary:
        "Runs hidden income and household scenarios so benefit answers match the current rule tables.",
    },
    G3: {
      name: "Consent before data fetch",
      summary: "Confirms each data pull matches what the resident agreed to in the app settings file.",
    },
    G4: {
      name: "Audit trail completeness",
      summary: "Checks that every decision step is logged without leaking personal data.",
    },
    G5: {
      name: "Accessibility review",
      summary: "Checks keyboard paths, labels, and contrast on citizen-facing screens.",
    },
    G6: {
      name: "Safe reuse across offices",
      summary:
        "Requires a fresh verification stamp before one office reuses another office's records.",
    },
    G7: {
      name: "Data used only for its program",
      summary: "Blocks food aid data from flowing into unrelated forms such as certificates.",
    },
    G8: {
      name: "Citizen agent safety",
      summary: "Requires a human click before an automated assistant submits an application.",
    },
    G9: {
      name: "Public incident report review",
      summary:
        "Blocks publishing vendor incident summaries until names, case numbers, and tax data are masked.",
    },
  };

  const tasks = {
    task_f1_pii: {
      name: "Demo failure: debug logging",
      summary: "Staging logs printed personal and income fields.",
      check: "G1",
    },
    task_f2_oracle: {
      name: "Demo failure: simplified eligibility math",
      summary: "Household size was skipped when testing income limits.",
      check: "G2",
    },
    task_f3_reuse: {
      name: "Demo failure: address reused too soon",
      summary: "A second county copied an address without a new verification stamp.",
      check: "G6",
    },
    task_f4_purpose: {
      name: "Demo failure: data crossed programs",
      summary: "Food aid fields were bundled into a certificate export.",
      check: "G7",
    },
    task_f5_agent: {
      name: "Demo failure: auto-submit without confirmation",
      summary: "The citizen assistant could file an application without a human click.",
      check: "G8",
    },
    task_f6_policy: {
      name: "Policy change test (FY2027 limits, synthetic)",
      summary: "New synthetic income limits broke eligibility until rules were updated.",
      check: "G2",
    },
    task_f7_leak: {
      name: "Leaky public incident draft (synthetic)",
      summary: "A draft public summary still held case numbers and small counts.",
      check: "G9",
    },
    task_manifest: { name: "Main application build", summary: "Full benefits workflow and agent tools." },
    task_cert_app: { name: "Certificate application build", summary: "Second request using the same compliance pack." },
  };

  const seedKeys = {
    F1: "task_f1_pii",
    F2: "task_f2_oracle",
    F3: "task_f3_reuse",
    F4: "task_f4_purpose",
    F5: "task_f5_agent",
    F6: "task_f6_policy",
    F7: "task_f7_leak",
  };

  function gateName(id) {
    return gates[id]?.name || "Compliance check";
  }

  function gateLine(id) {
    const g = gates[id];
    return g ? `${g.name}: ${g.summary}` : "Compliance check";
  }

  function taskName(taskId) {
    return tasks[taskId]?.name || taskId.replace(/^task_/, "").replace(/_/g, " ");
  }

  function checkStatusLabel(status) {
    if (status === "pass") return "passed";
    if (status === "fail") return "failed";
    return status || "";
  }

  function humanizeLogEvent(e) {
    const check = e.gate ? gateName(e.gate) : "";
    if (e.event === "gate_result") {
      return `${checkStatusLabel(e.status)}: ${check}. ${stripCodes(e.detail)}`;
    }
    if (e.event === "incident_opened") return `Incident opened. ${stripCodes(e.detail)}`;
    if (e.event === "incident_status") return `Status update. ${stripCodes(e.detail)}`;
    if (e.event === "report_published") return `Report publish attempt. ${stripCodes(e.detail)}`;
    if (e.event === "design_review") {
      return `${checkStatusLabel(e.status)}: Design review. ${stripCodes(e.detail)}`;
    }
    if (e.event === "ci_result") {
      return `${checkStatusLabel(e.status)}: CI before merge. ${stripCodes(e.detail)}`;
    }
    return stripCodes(e.detail);
  }

  const FACTORY_BRANCH = "gov-pack";

  const actorNames = {
    factory: "Factory orchestrator",
    "worker:w_00": "Planner worker",
    "worker:w_01": "Connector worker",
    "worker:w_02": "Rules worker",
    "worker:w_03": "Reuse worker",
    "worker:w_04": "Forms worker",
    "worker:w_05": "Assistant tools worker",
    "worker:w_10": "Certificate build worker",
    "repair:mask_pii": "Log redaction repair",
    "repair:restore_rule": "Eligibility rules repair",
    "repair:fix_provenance": "Reuse stamp repair",
    "repair:scope_purpose": "Program scope repair",
    "repair:human_confirm": "Human confirmation repair",
    "repair:design_layout": "Design layout repair",
    "repair:ci_lint": "CI lint repair",
    "reviewer:design": "Design reviewer",
    "ci:runner": "CI runner",
    "vendor:acct_team": "Vendor incident team",
    "monitor:release": "Release monitor",
  };

  function actorDisplay(actor) {
    if (!actor) return "—";
    if (actorNames[actor]) return actorNames[actor];
    if (actor.startsWith("worker:")) return "Build worker";
    if (actor.startsWith("repair:")) return "Factory repair agent";
    if (actor.startsWith("vendor:")) return "Vendor staff";
    if (actor.startsWith("monitor:")) return "Release monitor";
    return stripCodes(actor.replace(/_/g, " "));
  }

  function formatLogTime(ts) {
    if (!ts) return "—";
    const d = new Date(ts);
    const wall = d.toISOString().replace("T", " ").slice(0, 19);
    return `${wall} UTC`;
  }

  function logSummary(e) {
    return humanizeLogEvent(e);
  }

  function stripCodes(text) {
    if (!text) return "";
    return text
      .replace(/\bG[1-9]\b/g, "")
      .replace(/\bF[1-7]\b/g, "")
      .replace(/\bpii_leak\b/gi, "personal data leak")
      .replace(/\bhidden[_ ]oracle\b/gi, "eligibility policy test")
      .replace(/\bMCP\b/g, "citizen assistant API")
      .replace(/\bPII\b/g, "personal data")
      .replace(/\bSNAP\b/g, "food aid")
      .replace(/\breuse_provenance\b/gi, "safe reuse across offices")
      .replace(/\bpurpose_limitation\b/gi, "data used only for its program")
      .replace(/\bagent_interface\b/gi, "citizen assistant safety")
      .replace(/\bexcludes_pii\b/gi, "excludes personal data")
      .replace(/\bprovenance\b/gi, "verification stamp")
      .replace(/\bgov-manifest\.json\b/gi, "app settings file")
      .replace(/\bwcag\b/gi, "accessibility")
      .replace(/\s+/g, " ")
      .replace(/\s·\s/g, ". ")
      .trim();
  }

  const capabilityBlurbs = {
    "identity-link": "Mock national ID sign-in; only a token is stored, never the raw number in logs.",
    "resident-prefill": "Verify name, birth date, and address once, then prefill later forms with consent.",
    "address-change-sync": "Update your address once and sync it to other procedures you agreed to share with.",
    "consent-ledger": "Every data use is tied to a revocable consent record with a clear purpose.",
    "citizen-agent-mcp": "File through a personal assistant API; submits need a resident confirmation click.",
    "e-signature": "Mock electronic signature step with audit trail, no signature images in logs.",
    "fee-payment": "Mock fee quote and payment; no real card processing in the demo pack.",
    notifications: "Plain-language status updates on email or text, logged without full personal details.",
    "eligibility-rules": "Benefit and rules programs must match published rule tables and hidden test cases.",
  };

  window.GovDemoCopy = {
    gates,
    tasks,
    capabilityBlurbs,
    seedKeys,
    FACTORY_BRANCH,
    gateName,
    gateLine,
    taskName,
    actorDisplay,
    formatLogTime,
    logSummary,
    humanizeLogEvent,
    stripCodes,
    meterLegend: () =>
      Object.entries(gates).map(([id, g]) => ({ id, label: g.name.split(" ").slice(0, 2).join(" ") })),
  };
})();