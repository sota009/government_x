/* Mirror gov/accountability/redaction_lib.py for in-browser demo masking (synthetic data). */
(function (root) {
  const SSN_RE = /\b\d{3}-?\d{2}-?\d{4}\b/g;
  const CASE_RE = /\bCASE-[A-Z0-9-]+\b/gi;
  const EMAIL_RE = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g;
  const SALT = "gov-pack-synthetic-demo";

  async function hashCaseId(value) {
    const data = new TextEncoder().encode(`${SALT}:${value}`);
    const buf = await crypto.subtle.digest("SHA-256", data);
    const hex = [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
    return `case_hash_${hex.slice(0, 12)}`;
  }

  function redactTextSync(text, audience) {
    if (typeof text !== "string") return text;
    let out = text.replace(SSN_RE, "[REDACTED:SSN]").replace(EMAIL_RE, "[REDACTED:EMAIL]");
    if (audience === "public") {
      out = out.replace(CASE_RE, "[REDACTED:CASE_ID]");
    }
    return out;
  }

  async function redactText(text, audience) {
    if (typeof text !== "string") return text;
    if (audience !== "agency") return redactTextSync(text, audience);
    const parts = text.split(CASE_RE);
    const matches = text.match(CASE_RE) || [];
    if (!matches.length) return redactTextSync(text, audience);
    let out = redactTextSync(parts[0], audience);
    for (let i = 0; i < matches.length; i++) {
      out += (await hashCaseId(matches[i])) + redactTextSync(parts[i + 1] || "", audience);
    }
    return out;
  }

  function dropVendorFields(obj, audience) {
    if (audience === "vendor_internal") return;
    delete obj.fti_notes;
    delete obj.security_detail;
    delete obj.g9_public_publish_blocked;
    if (obj.fix && audience !== "vendor_internal") {
      delete obj.fix.agent_prompt_delta;
      delete obj.fix.raw_logs_ref;
    }
  }

  function suppressSmallCounts(obj, audience) {
    if (audience !== "public") return;
    const token = "<11";
    for (const [a, b] of [
      ["impact", "affected_cases_count"],
      ["impact", "wrong_decisions_count"],
      ["remediation", "cases_to_reprocess"],
    ]) {
      const parent = obj[a];
      if (parent && typeof parent[b] === "number" && parent[b] >= 1 && parent[b] <= 10) {
        parent[b] = token;
      }
    }
  }

  async function walk(node, audience) {
    if (Array.isArray(node)) {
      const out = [];
      for (const v of node) out.push(await walk(v, audience));
      return out;
    }
    if (node && typeof node === "object") {
      const out = {};
      for (const [k, v] of Object.entries(node)) {
        out[k] = await walk(v, audience);
      }
      return out;
    }
    if (typeof node === "string") return await redactText(node, audience);
    return node;
  }

  async function redactRecord(record, audience) {
    if (audience === "vendor_internal") {
      return JSON.parse(JSON.stringify(record));
    }
    const obj = JSON.parse(JSON.stringify(record));
    dropVendorFields(obj, audience);
    if (audience === "public") {
      delete obj.sample_case_refs;
    } else if (audience === "agency" && Array.isArray(obj.sample_case_refs)) {
      const hashed = [];
      for (const ref of obj.sample_case_refs) hashed.push(await hashCaseId(String(ref)));
      obj.sample_case_refs = hashed;
    }
    suppressSmallCounts(obj, audience);
    const walked = await walk(obj, audience);
    if (walked.classification) walked.classification = audience;
    return walked;
  }

  function scanLeaksPublic(record) {
    const text = JSON.stringify(record);
    const leaks = [];
    if (SSN_RE.test(text)) leaks.push("SSN-like pattern");
    if (CASE_RE.test(text)) leaks.push("raw CASE id");
    return leaks;
  }

  root.AccountabilityRedact = {
    redactRecord,
    redactTextSync,
    scanLeaksPublic,
  };
})(typeof window !== "undefined" ? window : globalThis);