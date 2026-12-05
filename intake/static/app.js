"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const SAMPLE = [
    "架空の「みなと坂商店街」の夏祭りを紹介する静的サイトを作りたい。",
    "トップページに開催日時と場所、出店の一覧（8店ほど、すべて架空）、当日のタイムテーブルを載せる。",
    "スマートフォンで見やすくしたい。サーバ側の処理やログインは不要で、HTML と CSS と少しの JavaScript だけで動くこと。",
  ].join("\n");
  let requestId = null;
  let busy = false;

  const show = (el, on) => { el.hidden = !on; };
  const fill = (ul, items) => {
    ul.replaceChildren(...items.map((t) => { const li = document.createElement("li"); li.textContent = t; return li; }));
  };
  const setError = (msg) => { $("error").textContent = msg || ""; show($("error"), !!msg); };

  async function post(path, payload) {
    let res;
    try {
      res = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Intake-Request": "1" },
        body: JSON.stringify(payload),
      });
    } catch (_e) {
      throw new Error("受付サーバに接続できませんでした。サーバが起動しているか確認してください。");
    }
    let data = null;
    try { data = await res.json(); } catch (_e) { /* 下で扱う */ }
    if (!res.ok || !data) throw new Error((data && data.error && data.error.message) || "エラーが発生しました。");
    return data;
  }

  function showResult(data) {
    const issue = data.issue;
    const link = $("result_link");
    if (issue.dry_run) {
      $("result_head").textContent = "ドライランで作成しました";
      $("result_text").textContent = "GitHub へは送っていません。Issue の本文はサーバ側の outbox フォルダに書き出しました（場所はサーバ起動時の表示を参照）。";
      show(link, false);
    } else {
      // サーバが検査済みの GitHub の URL だけをリンクにする。
      const ok = /^https:\/\/github\.com\/[^\s/]+\/[^\s/]+\/issues\/\d+$/.test(issue.url || "");
      $("result_head").textContent = data.duplicate ? "この要求の Issue は作成済みです" : "Issue を作成しました";
      $("result_text").textContent = data.duplicate
        ? "同じ要求の Issue が既にあるため、新しくは作っていません。"
        : "実装はこの Issue から始まります。";
      if (ok) { link.href = issue.url; link.textContent = "Issue #" + issue.number + " を開く（" + issue.url + "）"; }
      show(link, ok);
    }
    show($("result"), true);
    $("create").disabled = true;
    $("create_state").textContent = "";
  }

  function showPreview(data) {
    requestId = data.request_id;
    $("p_title").textContent = data.title;
    fill($("p_goal"), data.sections.goal);
    fill($("p_spec"), data.sections.spec);
    fill($("p_done"), data.sections.done);
    show($("dup_format"), data.duplicate && !data.issue);
    show($("preview"), true);
    show($("result"), false);
    $("create").disabled = false;
    if (data.issue) showResult(Object.assign({}, data, { duplicate: true }));
  }

  async function run(button, stateEl, label, fn) {
    if (busy) return;           // 連打・二重送信をしない（サーバ側でも重複を防いでいる）
    busy = true;
    setError("");
    $("format").disabled = true; $("create").disabled = true;
    stateEl.textContent = label;
    try { await fn(); } catch (e) { setError(e.message); stateEl.textContent = ""; }
    finally {
      busy = false;
      $("format").disabled = false;
      if (!$("result").hidden) $("create").disabled = true; else $("create").disabled = !requestId;
      if (stateEl.textContent === label) stateEl.textContent = "";
    }
  }

  $("sample").addEventListener("click", () => { $("text").value = SAMPLE; $("text").dispatchEvent(new Event("input")); });
  $("text").addEventListener("input", () => {
    $("count").textContent = $("text").value.length + " / 4000";
    // 要求を書き換えたら、前の整形結果では作成させない。
    requestId = null; show($("preview"), false); show($("result"), false);
  });
  $("format").addEventListener("click", () => run($("format"), $("format_state"), "Claude Code が整形しています…（数秒〜1分ほど）", async () => {
    showPreview(await post("/api/format", { text: $("text").value, public_ok: $("public_ok").checked }));
  }));
  $("create").addEventListener("click", () => run($("create"), $("create_state"), "GitHub Issue を作成しています…", async () => {
    showResult(await post("/api/issues", { request_id: requestId }));
  }));

  fetch("/api/status").then((r) => r.json()).then((s) => {
    if (s.dry_run) { $("mode").textContent = "ドライラン：GitHub へは送りません"; show($("mode"), true); $("create").textContent = "この内容で作成する（ドライラン）"; }
  }).catch(() => {});
})();
