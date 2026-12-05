"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const SAMPLE = [
    "架空の「みなと坂商店街」の夏祭りを紹介する静的サイトを作りたい。",
    "トップページに開催日時と場所、出店の一覧（8店ほど、すべて架空）、当日のタイムテーブルを載せる。",
    "スマートフォンで見やすくしたい。サーバ側の処理やログインは不要で、HTML と CSS と少しの JavaScript だけで動くこと。",
  ].join("\n");
  let requestId = null;   // 表示中の下書きの識別子。入力を変えたら捨てる。
  let created = false;
  let busy = false;

  const show = (el, on) => { el.hidden = !on; };
  const fill = (ul, items) => {
    ul.replaceChildren(...items.map((t) => { const li = document.createElement("li"); li.textContent = t; return li; }));
  };
  const setError = (msg) => { $("error").textContent = msg || ""; show($("error"), !!msg); };

  // 主色のボタンは常に1つ: 下書きが無ければ「送信して Issue を作成」、あれば「Issueを作成」。
  function sync() {
    const hasDraft = !!requestId;
    const blocked = busy || !$("public_ok").checked || !$("text").value.trim();
    $("submit").disabled = blocked;
    $("submit").classList.toggle("primary", !hasDraft);
    $("format").disabled = blocked;
    $("create").classList.toggle("primary", hasDraft && !created);
    $("create").disabled = busy || !$("public_ok").checked;   // チェックを外したら作成できない
    show($("create").parentElement, !created);
    show($("preview"), hasDraft);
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
    try { data = await res.json(); } catch (_e) { /* 下で扱う */ }
    if (!res.ok || !data) throw new Error((data && data.error && data.error.message) || "エラーが発生しました。");
    return data;
  }

  function showResult(data, existed) {
    const issue = data.issue;
    const link = $("result_link");
    // サーバが検査済みの GitHub の URL だけをリンクにする。
    const ok = !issue.dry_run && /^https:\/\/github\.com\/[^\s/]+\/[^\s/]+\/issues\/\d+$/.test(issue.url || "");
    if (issue.dry_run) $("result_text").textContent = "ドライラン完了・GitHubには未送信";
    else $("result_text").textContent = existed ? "作成済み" : "作成しました";
    if (ok) { link.href = issue.url; link.textContent = "Issue #" + issue.number; }
    show(link, ok);
    created = true;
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
    sync();
    if (data.issue) return showResult(data, data.duplicate);
    $("p_title").focus();
    $("preview").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  async function run(label, fn) {
    if (busy) return;           // 連打・二重送信をしない（サーバ側でも重複を防いでいる）
    busy = true;
    setError("");
    $("state").textContent = label;
    sync();
    try { await fn(); } catch (e) { setError(e.message); }
    finally { busy = false; $("state").textContent = ""; sync(); }
  }

  $("sample").addEventListener("click", () => { $("text").value = SAMPLE; $("text").dispatchEvent(new Event("input")); $("text").focus(); });
  $("text").addEventListener("input", () => {
    $("count").textContent = $("text").value.length + " / 4000";
    // 要求を書き換えたら、前の下書きでは作成させない。
    requestId = null; created = false; setError(""); sync();
  });
  $("public_ok").addEventListener("change", sync);
  // 通常運転: 1 回の送信で整形から Issue 作成まで進む。作成済みなので、待つ間に入力が変わっていても結果は出す。
  $("submit").addEventListener("click", () => run("整形して Issue を作成中…", async () => {
    showDraft(await post("/api/submit", { text: $("text").value, public_ok: $("public_ok").checked }));
  }));
  $("format").addEventListener("click", () => run("整形中…", async () => {
    const text = $("text").value;
    const data = await post("/api/format", { text, public_ok: $("public_ok").checked });
    // 待っている間に書き換えられた・チェックを外された下書きは出さない
    if ($("text").value === text && $("public_ok").checked) showDraft(data);
  }));
  $("create").addEventListener("click", () => run("作成中…", async () => {
    const id = requestId;
    if (!id || !$("public_ok").checked) return;
    const data = await post("/api/issues", { request_id: id });
    if (requestId === id) showResult(data, data.duplicate);
  }));

  fetch("/api/status").then((r) => r.json()).then((s) => { show($("mode"), !!s.dry_run); }).catch(() => {});
  sync();
})();
