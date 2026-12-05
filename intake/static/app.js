"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const SAMPLE = "住民票の交付申請に必要な持ち物を一覧で見たい";
  const TEMPLATES = {
    "tpl-static": "引っ越しの手続きに必要な書類と窓口を案内するページがほしい",
    "tpl-form": "粗大ごみの収集を申し込めるフォームがほしい",
    "tpl-dashboard": "申請の処理状況を一覧で確認したい",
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
      if (on) motion._island.set("run", "処理中", label || "処理中");
      else if (!created && !requestId) motion._island.set("idle", "入力待ち");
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
      throw new Error("サーバに接続できません。");
    }
    let data = null;
    try { data = await res.json(); } catch (_e) { /* handled below */ }
    if (!res.ok || !data) throw new Error((data && data.error && data.error.message) || "エラーが発生しました。");
    return data;
  }

  function showResult(data) {
    const issue = data.issue;
    const link = $("result_link");
    const ok = !issue.dry_run && /^https:\/\/github\.com\/[^\s/]+\/[^\s/]+\/issues\/\d+$/.test(issue.url || "");
    // 作成後に出すのは状態と Issue へのリンクだけ。
    if (issue.dry_run) $("result_text").textContent = "ドライラン完了・GitHubには未送信";
    else $("result_text").textContent = data.duplicate ? "作成済み" : "作成しました";
    if (ok) { link.href = issue.url; link.textContent = "Issue #" + issue.number; }
    show(link, ok);
    created = true;
    if (motion && motion._island) {
      motion._island.set("pass", issue.dry_run ? "ドライラン完了" : data.duplicate ? "作成済み" : "作成しました");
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
    if (motion && motion._island) motion._island.set("pass", "下書き");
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
      if (motion && motion._island) motion._island.set("fail", "エラー", e.message.slice(0, 48));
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
    if (motion && motion._island && !busy) motion._island.set("idle", "入力待ち");
    sync();
  });
  $("public_ok").addEventListener("change", sync);
  $("submit").addEventListener("click", () => run("整形して Issue を作成しています…", async () => {
    showDraft(await post("/api/submit", { text: $("text").value, public_ok: $("public_ok").checked }));
  }));
  $("format").addEventListener("click", () => run("整形しています…", async () => {
    const text = $("text").value;
    const data = await post("/api/format", { text, public_ok: $("public_ok").checked });
    if ($("text").value === text && $("public_ok").checked) showDraft(data);
  }));
  $("create").addEventListener("click", () => run("Issue を作成しています…", async () => {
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