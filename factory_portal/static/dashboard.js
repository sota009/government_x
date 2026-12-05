"use strict";
// Live progress of one app request, read from the public GitHub REST API by the visitor's own browser.
// Read-only and unauthenticated: only GET requests, no credentials, nothing is written anywhere.
//
// A stage is shown as confirmed only when the repository proves it for the selected issue:
//   Intake          the issue itself (label target:app)
//   Spec            the operator's "factory-form-accepted" comment naming the fingerprint of the current body
//   Implementation PR  the runner's pull request from factory/issue-<n>
//   Review and CI   check run `factory-ci` and the operator's review verdict, both for the PR's head commit
//   Merge           the pull request's merge commit on main
//   Dev / Production verification  jobs `dev` / `production` of a release.yml run whose commit contains that merge commit
// Everything else is Waiting (proven not to have happened yet), Unconfirmed (cannot be proven) or Unavailable (the read failed).
(function () {
  const STAGES = [
    ["intake", "Intake"], ["spec", "Spec"], ["pr", "Implementation PR"], ["review", "Review and CI"],
    ["merge", "Merge"], ["dev", "Dev verification"], ["production", "Production verification"],
  ];
  const STATE_LABEL = {
    done: "Confirmed", running: "Running", failed: "Failed", waiting: "Waiting", unknown: "Unconfirmed", unavailable: "Unavailable",
  };
  const APP_LABEL = "target:app";
  const FORM_LABEL = "intake:request";
  const FORM_PREFIX = "### 何を作ってほしいか\n\n";
  const SPEC_HEADINGS = ["達成したいこと", "仕様・制約", "完了条件"];
  const CI_CHECK = "factory-ci";
  const ACTIONS_APP = "github-actions";
  const ACTIONS_NAME = "GitHub Actions";
  const DETAIL_PATH = "/dashboard/detail/";
  // Jobs of pr-checks.yml that factory-ci waits for. The build passes the workflow's own list (config.ciChildren);
  // this one is used where there is no build (the snapshot collector, an older config).
  const CI_CHILDREN = ["ci-static", "ci-unit", "ci-e2e", "ci-site", "ci-gov", "ci-gov-ui"];
  const childJobs = (list) => (Array.isArray(list) && list.length && list.every((name) => typeof name === "string" && /^[A-Za-z0-9_-]{1,60}$/.test(name))
    ? list : CI_CHILDREN);
  const BASE_BRANCH = "main";
  // Names in .github/workflows/release.yml (factory_portal/tests check that they still match).
  const RELEASE = {
    file: "release.yml",
    path: ".github/workflows/release.yml",
    environment: "dev",
    devJob: "dev",
    devStep: "Verify every collected pull request on dev",
    productionJob: "production",
    productionStep: "Deploy the verified artifact to production",
  };
  const ARTIFACTS = { manifest: "app/gov-manifest.json", service: "app/service.json" };
  const PROCEDURE_NAMES = { "move-in": "Move-in notification", childbirth: "Birth registration and child allowance" };
  const MAX_PAGES = 5;
  const MAX_RELEASES = 4;
  const MAX_RUNS_PER_COMMIT = 3;
  const MAX_ARTIFACT_CHARS = 256 * 1024;
  const BASE_DELAY_MS = 120 * 1000;
  const SNAPSHOT_DELAY_MS = 60 * 1000;
  const RECENT_MS = 5 * 60 * 1000;
  const MAX_DELAY_MS = 30 * 60 * 1000;
  const RATE_RESERVE = 5;

  const SHA = /^[0-9a-f]{40}$/;
  const ID = /^[a-z][a-z0-9-]{0,63}$/;

  // ---------------------------------------------------------------- reading untrusted API data

  // The records on GitHub stay as they were filed. What this page prints is English: a title or free text that
  // was written in Japanese is replaced by the summary below (only while the record still reads exactly so) or
  // by a plain description, and the record itself is one link away.
  const JAPANESE = /[\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]/;
  const ENGLISH_TITLES = {
    "公開モック行政手続きアプリの英語化（Move-in and Birth Registration）": "Make the public mock government procedures app English (Move-in and Birth Registration)",
    "転入・出産の模擬受付を1画面で作成する": "Build a one-screen mock intake for move-in and childbirth",
    "[sota] 行政エージェントAPI用に開発・本番のWorkerとD1を用意する": "[sota] Provision dev and production Workers and D1 for the government agent API",
    "受付デモのトップページを見出しのみの表示にする": "Show only the heading on the intake demo's top page",
    "受付デモのトップページに持ち物の案内を一行追加する": "Add one line about what to bring to the intake demo's top page",
    "[Factory 実証用] 新着 PR の自動検知・再レビューを確認する": "[Factory proof] Confirm automatic detection and re-review of new PRs",
    "ファクトリー動作確認用の静的デモページ「開発要求の受付デモ」を作成する": "Create the static demo page \"Development request intake demo\" for checking the factory",
  };
  const english = (value, fallback) => (typeof value === "string" && JAPANESE.test(value) ? fallback : value);
  function displayTitle(number, title) {
    const original = typeof title === "string" ? title.trim() : "";
    if (!original) return `Request #${number}`;
    if (!JAPANESE.test(original)) return original;
    if (Object.prototype.hasOwnProperty.call(ENGLISH_TITLES, original)) return ENGLISH_TITLES[original];
    const repair = /^\[factory-repair\] PR #([1-9][0-9]{0,8}) の修正$/.exec(original);
    if (repair) return `[factory-repair] Fix for PR #${repair[1]}`;
    return `Request #${number} (title recorded in Japanese)`;
  }
  // A request closed as "not planned" was withdrawn: it is not a run.
  const cancelled = (state, reason) => state === "closed" && reason === "not_planned";

  function text(value, limit) {
    return typeof value === "string" ? value.slice(0, limit || 300) : "";
  }

  function login(user) {
    return user && typeof user === "object" ? text(user.login, 80) : "";
  }

  function sha(value) {
    return typeof value === "string" && SHA.test(value) ? value : "";
  }

  function githubUrl(value, repo) {
    return typeof value === "string" && value.startsWith(`https://github.com/${repo}/`) && !/[\s"<>]/.test(value)
      ? value : "";
  }

  function ids(raw) {
    const seen = [];
    for (const part of String(raw || "").split(",")) {
      const id = part.trim();
      if (ID.test(id) && !seen.includes(id)) seen.push(id);
    }
    return seen.slice(0, 20);
  }

  function unixNewlines(body) {
    return (typeof body === "string" ? body : "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  }

  // Same text as factory.rules.spec_digest hashes (line endings, trailing blanks and ticked boxes ignored).
  function specText(body) {
    return unixNewlines(body).trim().split("\n")
      .map((line) => line.replace(/\s+$/, "").replace(/^(\s*[-*+] )\[[xX]\] /, "$1[ ] "))
      .join("\n");
  }

  function specFacts(body) {
    const unix = unixNewlines(body);
    const lines = unix.split("\n");
    const headings = new Set();
    for (const line of lines) {
      const m = /^##[ \t]+(.*?)[ \t]*#*[ \t]*$/.exec(line);
      if (m) headings.add(m[1].trim());
    }
    const requestIds = [];
    for (const line of lines) {
      const m = /^<!-- intake-request-id: ([0-9a-f]{24}) -->\s*$/.exec(line);
      if (m) requestIds.push(m[1]);
    }
    const caps = /<!--\s*intake-capabilities-v1:([^>]*)-->/.exec(unix);
    const procedures = /<!-- intake-agent-procedures-v1:([a-z0-9,-]*) -->/.exec(unix);
    return {
      form: unix.startsWith(FORM_PREFIX),
      headings: SPEC_HEADINGS.every((name) => headings.has(name)),
      requestId: requestIds.length === 1 ? requestIds[0] : "",
      incident: /^<!-- factory-incident v=1 key=[0-9a-f]{12} class=app /.test(lines[0] || ""),
      capabilities: caps ? ids(caps[1]) : [],
      procedures: procedures ? ids(procedures[1]) : [],
    };
  }

  // `factory-review: approved|changes-requested` + `sha: <40 hex>` (reviewer/review.py, repair/signals.py).
  function parseVerdict(body) {
    const lines = unixNewlines(body).trim().split("\n");
    if (lines.length < 2) return null;
    const head = /^factory-review:\s*(changes-requested|approved)$/.exec(lines[0].trim());
    const commit = /^sha:\s*([0-9a-f]{40})$/.exec(lines[1].trim());
    return head && commit ? { kind: head[1] === "approved" ? "approved" : "changes", sha: commit[1] } : null;
  }

  // What the factory's own comments on the request issue say (factory/rules.py, runner/render.py).
  function issueCommentKind(body, issueNumber) {
    const unix = unixNewlines(body);
    const first = unix.split("\n", 1)[0].trim();
    let m = /^<!-- factory-form-accepted issue=(\d+) request=([0-9a-f]{24}) spec=([0-9a-f]{12}) -->$/.exec(first);
    if (m && Number(m[1]) === issueNumber) return { kind: "accepted", requestId: m[2], spec: m[3] };
    // `gate=<revision of the local checks>` is added when the last attempt was refused by the local checks.
    m = /^<!-- factory-flow-parked issue=(\d+) body=[0-9a-f]+ reason=([a-z-]{1,45})(?: gate=([0-9a-f]+))? -->$/.exec(first);
    if (m && Number(m[1]) === issueNumber) {
      return { kind: m[2].startsWith("form-") ? "form-parked" : "runner-parked", gate: Boolean(m[3]) };
    }
    // The checks changed since such a stop: the factory will try the implementation once more.
    m = /^<!-- factory-flow-gate-retry issue=(\d+) body=[0-9a-f]+ gate=[0-9a-f]+ -->$/.exec(first);
    if (m && Number(m[1]) === issueNumber) return { kind: "gate-retry" };
    if (unix.startsWith("🤖 factory runner が着手しました")) return { kind: "started" };
    if (unix.startsWith("🤖 factory runner は PR を作成できませんでした")) return { kind: "runner-failed" };
    return null;
  }

  function normalizers(repo, issueNumber, operator, digest) {
    const url = (value) => githubUrl(value, repo);
    return {
      async issue(raw) {
        if (!raw || typeof raw !== "object" || raw.number !== issueNumber) throw new Error("not the issue");
        const facts = specFacts(raw.body);
        let fingerprint = "";
        try {
          fingerprint = text(await digest(specText(raw.body)), 12);
        } catch (error) {
          fingerprint = "";
        }
        return {
          number: raw.number, title: text(raw.title, 300), state: text(raw.state, 20),
          stateReason: text(raw.state_reason, 40), user: login(raw.user), isPull: Boolean(raw.pull_request),
          labels: (Array.isArray(raw.labels) ? raw.labels : []).map((l) => text(l && l.name, 80)).filter(Boolean),
          url: url(raw.html_url), createdAt: text(raw.created_at, 30), updatedAt: text(raw.updated_at, 30),
          spec: Object.assign(facts, { digest: fingerprint }),
        };
      },
      issueComment(raw) {
        const found = issueCommentKind(raw && raw.body, issueNumber);
        return found && Object.assign(found, { user: login(raw.user), at: text(raw.created_at, 30), url: url(raw.html_url) });
      },
      prComment(raw) {
        const verdict = parseVerdict(raw && raw.body);
        return verdict && Object.assign(verdict, { user: login(raw.user), at: text(raw.created_at, 30), url: url(raw.html_url) });
      },
      review(raw) {
        const explicit = parseVerdict(raw && raw.body);
        const state = text(raw && raw.state, 30);
        const verdict = explicit || (state === "APPROVED" ? { kind: "approved", sha: sha(raw.commit_id) }
          : state === "CHANGES_REQUESTED" ? { kind: "changes", sha: sha(raw.commit_id) } : null);
        return verdict && Object.assign(verdict, { user: login(raw.user), at: text(raw.submitted_at, 30), url: url(raw.html_url) });
      },
      pull(raw) {
        const head = (raw && raw.head) || {};
        let marker = null;
        const markers = unixNewlines(raw && raw.body).match(/^<!-- factory-runner (\{.*\}) -->\s*$/gm) || [];
        try {
          marker = markers.length ? JSON.parse(markers[markers.length - 1].replace(/^<!-- factory-runner /, "").replace(/ -->\s*$/, "")) : null;
        } catch (error) {
          marker = null;
        }
        const branch = text(head.ref, 120);
        const own = branch === `factory/issue-${issueNumber}`
          && text(head.repo && head.repo.full_name, 200).toLowerCase() === repo.toLowerCase()
          && Boolean(marker) && marker.issue === issueNumber && marker.branch === branch;
        // Only the runner's own pull request counts (factory.rules.factory_pr).
        if (!own || login(raw.user) !== operator || !Number.isInteger(raw.number)) return null;
        return {
          number: raw.number, title: text(raw.title, 300), user: login(raw.user), state: text(raw.state, 20),
          draft: raw.draft === true, base: text(raw.base && raw.base.ref, 120), head: sha(head.sha),
          mergedAt: text(raw.merged_at, 30), mergeSha: raw.merged_at ? sha(raw.merge_commit_sha) : "",
          createdAt: text(raw.created_at, 30), updatedAt: text(raw.updated_at, 30), url: url(raw.html_url),
        };
      },
      checks(raw) {
        if (!raw || !Array.isArray(raw.check_runs)) throw new Error("no check runs");
        return raw.check_runs.filter((run) => run && Number.isInteger(run.id)).map((run) => ({
          id: run.id, name: text(run.name, 120), status: text(run.status, 30), conclusion: text(run.conclusion, 30),
          app: text(run.app && run.app.slug, 60), url: url(run.html_url),
          at: text(run.completed_at || run.started_at, 30),
        }));
      },
      deployment(raw) {
        const commit = sha(raw && raw.sha);
        return commit && raw.environment === RELEASE.environment
          ? { sha: commit, createdAt: text(raw.created_at, 30) } : null;
      },
      compare(raw) {
        if (!raw || typeof raw.status !== "string") throw new Error("no comparison");
        return { status: text(raw.status, 20) };
      },
      runs(raw) {
        if (!raw || !Array.isArray(raw.workflow_runs)) throw new Error("no workflow runs");
        return raw.workflow_runs.filter((run) => run && Number.isInteger(run.id)).map((run) => ({
          id: run.id, path: text(run.path, 200), headSha: sha(run.head_sha), branch: text(run.head_branch, 120),
          status: text(run.status, 30), attempt: Number.isInteger(run.run_attempt) ? run.run_attempt : 1,
          url: url(run.html_url),
        }));
      },
      jobs(raw) {
        if (!raw || !Array.isArray(raw.jobs)) throw new Error("no jobs");
        return raw.jobs.map((job) => ({
          name: text(job && job.name, 120), status: text(job && job.status, 30),
          conclusion: text(job && job.conclusion, 30), url: url(job && job.html_url),
          at: text(job && (job.completed_at || job.started_at), 30),
          steps: (Array.isArray(job && job.steps) ? job.steps : []).map((step) => ({
            name: text(step && step.name, 200), conclusion: text(step && step.conclusion, 30),
          })),
        }));
      },
    };
  }

  function strings(value, limit) {
    return Array.isArray(value) ? value.filter((v) => typeof v === "string" && v).map((v) => text(v, 120)).slice(0, limit) : [];
  }

  // The settings of a listed capability are the top-level object under its key (identity-link -> identity_link).
  function settingsOf(data) {
    const out = [];
    for (const item of Array.isArray(data.capabilities) ? data.capabilities.slice(0, 20) : []) {
      const id = item && typeof item.id === "string" && ID.test(item.id) ? item.id : "";
      const key = id.replace(/-/g, "_");
      const value = id && Object.prototype.hasOwnProperty.call(data, key) ? data[key] : null;
      if (value && typeof value === "object") out.push({ id, key, value: text(JSON.stringify(value), 400) });
    }
    return out;
  }

  const ARTIFACT_READERS = {
    manifest(data) {
      const tools = data.agent_interface && Array.isArray(data.agent_interface.tools) ? data.agent_interface.tools : [];
      return {
        appName: text(data.app_name, 200),
        capabilities: ids((Array.isArray(data.capabilities) ? data.capabilities : []).map((c) => (c && c.id) || "").join(",")),
        programs: strings(data.programs, 30),
        tools: strings(tools.map((tool) => tool && tool.name), 30),
        settings: settingsOf(data),
      };
    },
    service(data) {
      const procedures = ids(strings(data.procedures, 20).join(","));
      const workflows = data.workflows && typeof data.workflows === "object" ? data.workflows : {};
      const titles = {};
      for (const id of procedures) {
        const title = Object.prototype.hasOwnProperty.call(workflows, id) ? text(workflows[id] && workflows[id].title, 120) : "";
        if (title) titles[id] = title;
      }
      return { version: Number.isInteger(data.version) ? data.version : 0, procedures, titles };
    },
  };

  // ---------------------------------------------------------------- collecting (one round of GETs)

  const isList = (value, check) => Array.isArray(value) && value.every((item) => item && typeof item === "object" && (!check || check(item)));

  // The shape `derive` relies on, for values that did not come straight from the normalizers above.
  function validKnown(key, data, issueNumber) {
    const kind = key.split(":")[0];
    if (kind === "issue") {
      return Boolean(data) && data.number === issueNumber && isList([data.spec]) && Array.isArray(data.labels)
        && Array.isArray(data.spec.capabilities) && Array.isArray(data.spec.procedures);
    }
    if (["comments", "prComments", "reviews", "deployments"].includes(kind)) return isList(data);
    if (kind === "pulls") return isList(data, (p) => Number.isInteger(p.number));
    if (kind === "checks" || kind === "runs") return isList(data, (r) => Number.isInteger(r.id));
    if (kind === "jobs") return isList(data, (j) => isList(j.steps));
    if (kind === "compare") return isList([data]) && typeof data.status === "string";
    if (kind === "artifact") {
      return isList([data]) && typeof data.present === "boolean" && (!data.valid || isList([data.value]));
    }
    return false;
  }

  /** The `known` values of a published snapshot file, or null when the file is not for this request. */
  function readSnapshot(payload, repo, issueNumber) {
    const ok = payload && typeof payload === "object" && payload.version === 1 && payload.repo === repo
      && payload.issue === issueNumber && payload.known && typeof payload.known === "object";
    return ok ? payload.known : null;
  }

  /** The request list of a published snapshot index, or null. */
  function readSnapshotIndex(payload, repo) {
    const ok = payload && typeof payload === "object" && payload.version === 1 && payload.repo === repo
      && Number.isFinite(payload.generatedAt) && isList(payload.requests, (r) => Number.isInteger(r.number));
    return ok ? {
      at: payload.generatedAt,
      items: payload.requests.slice(0, 100).filter((r) => !cancelled(r.state, r.stateReason)).map((r) => ({
        number: r.number, title: text(r.title, 300), state: text(r.state, 20), createdAt: text(r.createdAt, 30),
      })),
    } : null;
  }

  function failure(kind, status, resetAt) {
    return { ok: false, kind, status: status || 0, resetAt: resetAt || 0 };
  }

  /**
   * Reads everything that is known about one request. Each resource is kept after it was read once:
   * when a later read fails, the earlier value is returned marked `stale` instead of being dropped.
   * options: repo, operator, issue, fetch, now() -> ms, digest(text) -> Promise<first 12 hex of sha256>,
   *          apiBase, rawBase, known (state restored from an earlier visit, optional)
   */
  function createTracker(options) {
    const repo = options.repo;
    const issueNumber = options.issue;
    const apiBase = `${options.apiBase || "https://api.github.com"}/repos/${repo}`;
    const rawBase = `${options.rawBase || "https://raw.githubusercontent.com"}/${repo}`;
    const now = options.now || (() => Date.now());
    const norm = normalizers(repo, issueNumber, options.operator, options.digest);
    const known = {};
    let round = null;
    // While GitHub's anonymous quota is used up, nothing is sent to the API: the answer is already known.
    let limitedUntil = Number.isFinite(options.limitedUntil) ? options.limitedUntil : 0;
    const newRound = () => ({
      calls: 0, errors: [], rate: null,
      blocked: now() < limitedUntil ? failure("rate", 403, limitedUntil) : null,
    });

    // Takes over values read earlier (this browser's own store, or the portal's published snapshot) where
    // they are newer than what is already known. Anything that does not have the expected shape is ignored.
    function seed(entries) {
      for (const [key, entry] of Object.entries(entries && typeof entries === "object" ? entries : {})) {
        if (!entry || typeof entry !== "object" || !Number.isFinite(entry.at) || !validKnown(key, entry.data, issueNumber)) continue;
        if (!known[key] || known[key].at < entry.at) known[key] = { data: entry.data, at: entry.at, tag: text(entry.tag, 40) };
      }
    }
    seed(options.known);

    async function send(url, json) {
      // Once GitHub says the quota is used up, nothing else is asked in this round.
      if (round.blocked && json) return round.blocked; // files by commit are not part of the API quota
      round.calls += 1;
      let response;
      try {
        response = await options.fetch(url, json ? { headers: { Accept: "application/vnd.github+json" } } : {});
      } catch (error) {
        return failure("network");
      }
      const header = (name) => (response.headers && response.headers.get ? response.headers.get(name) : null);
      const remaining = parseInt(header("x-ratelimit-remaining"), 10);
      const reset = parseInt(header("x-ratelimit-reset"), 10) * 1000;
      if (json && Number.isFinite(remaining) && Number.isFinite(reset)) round.rate = { remaining, resetAt: reset };
      if (response.status === 200) {
        try {
          return { ok: true, data: json ? await response.json() : await response.text() };
        } catch (error) {
          return failure("invalid", 200);
        }
      }
      if (response.status === 404) return failure("missing", 404);
      const retryAfter = parseInt(header("retry-after"), 10);
      if (response.status === 429 || (response.status === 403 && (remaining === 0 || Number.isFinite(retryAfter)))) {
        const limited = failure("rate", response.status, Number.isFinite(retryAfter) ? now() + retryAfter * 1000 : reset || 0);
        if (!json) return limited;
        round.blocked = limited;
        limitedUntil = limited.resetAt;
        return limited;
      }
      if (response.status === 401 || response.status === 403) return failure("forbidden", response.status);
      return failure("server", response.status);
    }

    function settle(key, label, result, tag) {
      if (result.ok) {
        known[key] = { data: result.data, at: now(), tag: tag || "" };
        return { data: result.data, at: known[key].at };
      }
      const error = { key, label, kind: result.kind, status: result.status, resetAt: result.resetAt };
      round.errors.push(error);
      const prev = known[key];
      return prev ? { data: prev.data, at: prev.at, stale: true, error } : { error };
    }

    function reusable(key, tag, keep) {
      const prev = known[key];
      if (!prev) return null;
      return (tag && prev.tag === tag) || (keep && keep(prev.data)) ? { data: prev.data, at: prev.at } : null;
    }

    async function one(key, label, path, normalize, opts) {
      const kept = reusable(key, opts && opts.tag, opts && opts.keep);
      if (kept) return kept;
      let result = await send(apiBase + path, true);
      if (result.ok) {
        try {
          result = { ok: true, data: await normalize(result.data) };
        } catch (error) {
          result = failure("invalid", 200);
        }
      }
      return settle(key, label, result, opts && opts.tag);
    }

    async function list(key, label, path, normalize, opts) {
      const kept = reusable(key, opts && opts.tag, opts && opts.keep);
      if (kept) return kept;
      const items = [];
      let result = { ok: true };
      for (let page = 1; page <= MAX_PAGES; page += 1) {
        result = await send(`${apiBase}${path}${path.includes("?") ? "&" : "?"}per_page=100&page=${page}`, true);
        if (result.ok && !Array.isArray(result.data)) result = failure("invalid", 200);
        if (!result.ok) break;
        for (const raw of result.data) {
          const item = raw && typeof raw === "object" ? normalize(raw) : null;
          if (item) items.push(item);
        }
        if (result.data.length < 100) break;
      }
      return settle(key, label, result.ok ? { ok: true, data: items } : result, opts && opts.tag);
    }

    // A file of the implementation at one exact commit. 404 means the file is not in that commit.
    async function artifact(name, commit) {
      const key = `artifact:${name}@${commit}`;
      const kept = reusable(key, "", () => true);
      if (kept) return kept;
      let result = await send(`${rawBase}/${commit}/${ARTIFACTS[name]}`, false);
      if (!result.ok && result.kind === "missing") result = { ok: true, data: { present: false } };
      else if (result.ok) {
        let value = null;
        try {
          const parsed = result.data.length <= MAX_ARTIFACT_CHARS ? JSON.parse(result.data) : null;
          value = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? ARTIFACT_READERS[name](parsed) : null;
        } catch (error) {
          value = null;
        }
        result = { ok: true, data: { present: true, valid: Boolean(value), value } };
      }
      return settle(key, ARTIFACTS[name], result);
    }

    async function release(pr) {
      const merge = pr.mergeSha;
      const deployments = await list("deployments", "deployments to dev",
        `/deployments?environment=${RELEASE.environment}`, norm.deployment);
      const entries = [];
      if (!deployments.data) return { deployments, entries };
      const commits = [];
      for (const d of deployments.data.slice().sort((a, b) => (a.createdAt < b.createdAt ? -1 : 1))) {
        if (d.createdAt >= pr.mergedAt && !commits.includes(d.sha)) commits.push(d.sha);
      }
      for (const commit of commits.slice(0, MAX_RELEASES)) {
        const entry = { sha: commit, runs: [] };
        entries.push(entry);
        entry.compare = commit === merge ? { data: { status: "identical" }, at: now() }
          : await one(`compare:${merge}...${commit}`, "commit comparison", `/compare/${merge}...${commit}?per_page=1`,
            norm.compare, { keep: () => true });
        if (!entry.compare.data || !["ahead", "identical"].includes(entry.compare.data.status)) continue;
        entry.list = await one(`runs:${commit}`, "release runs",
          `/actions/workflows/${RELEASE.file}/runs?head_sha=${commit}&per_page=20`, norm.runs);
        const runs = (entry.list.data || [])
          .filter((run) => run.path === RELEASE.path && run.headSha === commit && run.branch === BASE_BRANCH)
          .sort((a, b) => a.id - b.id).slice(0, MAX_RUNS_PER_COMMIT);
        for (const run of runs) {
          const jobs = await one(`jobs:${run.id}:${run.attempt}`, "release jobs", `/actions/runs/${run.id}/jobs?per_page=50`,
            norm.jobs, { keep: (data) => run.status === "completed" && data.every((job) => job.status === "completed") });
          entry.runs.push({ run, jobs });
        }
        if (releaseState(entries, "production").state === "done") break;
      }
      return { deployments, entries };
    }

    async function collect() {
      round = newRound();
      const snap = { issueNumber, at: now() };
      snap.issue = await one("issue", "Issue", `/issues/${issueNumber}`, norm.issue);
      const issue = snap.issue.data;
      if (issue && !issue.isPull && issue.labels.includes(APP_LABEL)) {
        snap.comments = await list("comments", "Issue comments", `/issues/${issueNumber}/comments`,
          norm.issueComment, { tag: snap.issue.stale ? "" : issue.updatedAt });
        const owner = repo.split("/")[0];
        snap.pulls = await list("pulls", "implementation PR", `/pulls?head=${owner}:factory/issue-${issueNumber}&state=all`,
          norm.pull, { keep: (data) => Boolean(choosePull(data) && choosePull(data).mergedAt) });
        const pr = snap.pulls.data ? choosePull(snap.pulls.data) : null;
        if (pr && pr.head) {
          const tag = snap.pulls.stale ? "" : pr.updatedAt;
          snap.prComments = await list(`prComments:${pr.number}`, "PR comments", `/issues/${pr.number}/comments`,
            norm.prComment, { tag });
          snap.reviews = await list(`reviews:${pr.number}`, "PR reviews", `/pulls/${pr.number}/reviews`,
            norm.review, { tag });
          snap.checks = await one(`checks:${pr.head}`, "CI results", `/commits/${pr.head}/check-runs?per_page=100`,
            norm.checks, { keep: (data) => Boolean(pr.mergedAt) && ["pass", "fail"].includes(ciStatus(data).state) });
          snap.artifacts = {};
          for (const name of Object.keys(ARTIFACTS)) snap.artifacts[name] = await artifact(name, pr.head);
          if (pr.mergedAt && pr.mergeSha && pr.base === BASE_BRANCH) snap.release = await release(pr);
        }
      }
      snap.errors = round.errors;
      snap.rate = round.rate;
      snap.calls = round.calls;
      snap.limitedUntil = limitedUntil;
      return snap;
    }

    // The app requests to choose from (one GET; used by the page without ?issue=).
    async function listRequests() {
      round = newRound();
      let result = await send(
        `${apiBase}/issues?labels=${encodeURIComponent(APP_LABEL)}&state=all&sort=created&direction=desc&per_page=50`, true);
      if (result.ok && !Array.isArray(result.data)) result = failure("invalid", 200);
      if (!result.ok) return { error: result };
      return {
        data: result.data.filter((raw) => raw && Number.isInteger(raw.number) && !raw.pull_request
          && !cancelled(raw.state, raw.state_reason)).map((raw) => ({
          number: raw.number, title: text(raw.title, 300), state: text(raw.state, 20), createdAt: text(raw.created_at, 30),
        })),
      };
    }

    return { collect, listRequests, seed, known };
  }

  // ---------------------------------------------------------------- deciding what is proven

  // Open first, else the newest merged, else the newest closed (runner.github.find_pr).
  function choosePull(pulls) {
    const newest = (items) => items.slice().sort((a, b) => b.number - a.number)[0] || null;
    return newest(pulls.filter((p) => p.state === "open"))
      || newest(pulls.filter((p) => p.mergedAt)) || newest(pulls);
  }

  // Only the newest run of each GitHub Actions job counts and only `factory-ci` decides (repair/signals.py).
  function ciStatus(checks, childNames) {
    const names = childJobs(childNames);
    let gate = null;
    for (const run of checks) {
      if (run.app === ACTIONS_APP && run.name === CI_CHECK && (!gate || run.id > gate.id)) gate = run;
    }
    if (!gate) {
      // The gate job appears only after its child jobs. A child of pr-checks on this commit shows that GitHub
      // Actions is at work; whatever the children conclude, only `factory-ci` decides the result.
      const children = checks.filter((run) => run.app === ACTIONS_APP && names.includes(run.name))
        .sort((a, b) => b.id - a.id);
      const active = children.find((run) => run.status !== "completed") || children[0];
      return active ? { state: "children", url: active.url, at: active.at || "", names: [...new Set(children.map((run) => run.name))].sort() }
        : { state: "none", url: "" };
    }
    if (gate.status !== "completed") return { state: "running", url: gate.url, at: gate.at || "" };
    if (gate.conclusion === "success") return { state: "pass", url: gate.url, at: gate.at || "" };
    if (gate.conclusion === "failure" || gate.conclusion === "timed_out") return { state: "fail", url: gate.url, at: gate.at || "" };
    return { state: "inconclusive", url: gate.url, conclusion: gate.conclusion };
  }

  // Newest verdict the operator gave for exactly this head commit.
  function reviewVerdict(head, operator, comments, reviews) {
    const found = [...(comments || []), ...(reviews || [])]
      .filter((v) => v.user === operator && v.sha === head)
      .sort((a, b) => (a.at < b.at ? -1 : a.at > b.at ? 1 : 0));
    return found.length ? found[found.length - 1] : null;
  }

  function jobState(jobs, jobName, stepName) {
    const job = jobs.find((j) => j.name === jobName);
    if (!job || job.conclusion === "skipped") return null;
    if (job.status !== "completed") return { state: job.status === "waiting" ? "waiting" : "running", job };
    if (job.conclusion === "failure" || job.conclusion === "timed_out") return { state: "failed", job };
    const step = job.steps.find((s) => s.name === stepName);
    return { state: job.conclusion === "success" && step && step.conclusion === "success" ? "done" : "unknown", job };
  }

  // The first release that proves the stage wins; otherwise what the newest attempt shows.
  // A green run whose job was skipped is no evidence, and neither is a commit that does not contain the merge.
  function releaseState(entries, stage) {
    const jobName = stage === "dev" ? RELEASE.devJob : RELEASE.productionJob;
    const stepName = stage === "dev" ? RELEASE.devStep : RELEASE.productionStep;
    const result = { state: "none", attempts: 0, incomplete: false, stale: false };
    for (const entry of entries) {
      if (!entry.compare || !entry.compare.data) {
        result.incomplete = true;
        continue;
      }
      if (!["ahead", "identical"].includes(entry.compare.data.status)) continue;
      if (!entry.list || !entry.list.data) {
        result.incomplete = true;
        continue;
      }
      for (const item of entry.runs) {
        if (!item.jobs.data) {
          result.incomplete = true;
          continue;
        }
        result.attempts += 1;
        const found = jobState(item.jobs.data, jobName, stepName);
        if (!found) continue;
        Object.assign(result, {
          state: found.state, job: found.job, run: item.run, sha: entry.sha,
          at: item.jobs.at, stale: Boolean(item.jobs.stale || entry.list.stale),
        });
        if (found.state === "done") return result;
      }
    }
    return result;
  }

  function short(commit) {
    return (commit || "").slice(0, 7);
  }

  function failureText(error) {
    if (!error) return "";
    if (error.kind === "rate") return "GitHub's anonymous read limit has been reached";
    if (error.kind === "network") return "GitHub could not be reached";
    if (error.kind === "forbidden") return `GitHub refused the read (${error.status})`;
    if (error.kind === "missing") return "not found on GitHub (404)";
    if (error.kind === "invalid") return "GitHub's answer could not be read";
    return `GitHub returned an error (${error.status})`;
  }

  /** Turns one collected snapshot into what the page shows. Pure: no clock, no network, no DOM. */
  function derive(snap, options) {
    const repo = options.repo;
    const operator = options.operator;
    const n = snap.issueNumber;
    const root = `https://github.com/${repo}`;
    const view = {
      issueNumber: n, at: snap.at, errors: snap.errors || [], rate: snap.rate || null, calls: snap.calls || 0,
      links: [
        { label: `Issue #${n}`, url: `${root}/issues/${n}` },
        { label: "Implementation PR (branch factory/issue-" + n + ")", url: `${root}/pulls?q=${encodeURIComponent(`is:pr head:factory/issue-${n}`)}` },
        { label: "release runs", url: `${root}/actions/workflows/${RELEASE.file}` },
      ],
      stages: [], content: null, final: false,
    };
    view.rateLimit = view.errors.find((e) => e.kind === "rate") || null;
    view.limitedUntil = snap.limitedUntil || 0;
    const issueRes = snap.issue || {};
    const issue = issueRes.data;
    if (!issue) {
      view.problem = issueRes.error && issueRes.error.kind === "missing" ? "missing" : "unavailable";
      view.problemText = view.problem === "missing" ? `Issue #${n} was not found.` : `Issue #${n} could not be read: ${failureText(issueRes.error)}.`;
      view.final = view.problem === "missing";
      return view;
    }
    view.issue = { number: n, title: displayTitle(n, issue.title), originalTitle: issue.title, state: issue.state, user: issue.user, url: issue.url || `${root}/issues/${n}`,
      createdAt: issue.createdAt, stale: Boolean(issueRes.stale), at: issueRes.at };
    if (cancelled(issue.state, issue.stateReason) && !issue.isPull) {
      view.problem = "cancelled";
      view.problemText = `Issue #${n} was closed as not planned. It is not shown as a run.`;
      view.final = true;
      return view;
    }
    if (issue.isPull || !issue.labels.includes(APP_LABEL)) {
      view.problem = "not-app";
      view.problemText = issue.isPull ? `#${n} is a pull request, not an app request (an Issue labelled ${APP_LABEL}).`
        : `Issue #${n} has no ${APP_LABEL} label. It is not an app request, so no progress is shown.`;
      view.final = true;
      return view;
    }

    const have = (res) => Boolean(res && res.data);
    // who/when: the account and the time GitHub records for the evidence ("" when there is none yet).
    const stage = (id, state, detail, evidence, sources, who, when) => {
      const used = (sources || []).filter(Boolean);
      const failed = used.find((res) => res.error && !res.data);
      const stale = used.filter((res) => res.stale);
      view.stages.push({
        id, label: STAGES.find((s) => s[0] === id)[1], state, stateLabel: STATE_LABEL[state], detail,
        evidence: (evidence || []).filter((e) => e && e.url),
        stale: stale.length > 0, checkedAt: stale.length ? Math.min(...stale.map((res) => res.at)) : 0,
        error: failureText((failed || stale[0] || {}).error),
        actor: who || "", when: when || "",
      });
    };
    const link = (label, url) => ({ label, url });
    const comments = snap.comments || {};
    const own = (comments.data || []).filter((c) => c.user === operator);
    const spec = issue.spec;

    // Intake
    stage("intake", "done", `${issue.user} opened Issue #${n}.`, [link(`Issue #${n}`, view.issue.url)], [issueRes], issue.user, issue.createdAt);

    // Spec
    let specDone = false;
    if (spec.form) {
      const parked = own.filter((c) => c.kind === "form-parked").pop();
      if (parked) stage("spec", "failed", "The request could not be turned into a spec, so automatic processing has stopped.", [link("Stop record", parked.url)], [issueRes, comments], operator, parked.at);
      else if (!have(comments)) stage("spec", "unavailable", "The Issue comments could not be read, so the spec record cannot be confirmed.", [], [comments]);
      else stage("spec", "waiting", "The body is still as submitted through the form. There is no spec record yet.", [], [issueRes, comments]);
    } else if (issue.labels.includes(FORM_LABEL)) {
      const accepted = own.filter((c) => c.kind === "accepted");
      const match = accepted.find((c) => spec.requestId && c.requestId === spec.requestId && spec.digest && c.spec === spec.digest);
      specDone = Boolean(match) && spec.headings;
      if (specDone) stage("spec", "done", `${operator} recorded the acceptance, and that record matches the fingerprint of the current body (${spec.digest}).`, [link("Acceptance record", match.url)], [issueRes, comments], operator, match.at);
      else if (!have(comments)) stage("spec", "unavailable", "The Issue comments could not be read, so the acceptance record cannot be confirmed.", [], [comments]);
      else if (accepted.length) stage("spec", "unknown", "There is an acceptance record, but it does not match the current body (the body changed after the record).", [link("Acceptance record", accepted[accepted.length - 1].url)], [issueRes, comments]);
      else stage("spec", "unknown", "The body is not in the form's shape, but there is no acceptance record comment.", [], [issueRes, comments]);
    } else {
      specDone = issue.user === operator && spec.headings && (Boolean(spec.requestId) || spec.incident);
      if (specDone) stage("spec", "done", `A spec Issue written by ${operator} (it carries the acceptance marker and the goal, constraints and completion criteria sections).`, [link(`Issue #${n}`, view.issue.url)], [issueRes], operator, issue.createdAt);
      else stage("spec", "unknown", "There is no record that confirms this as a spec.", [], [issueRes]);
    }

    // Implementation PR
    const pulls = snap.pulls || {};
    const pr = have(pulls) ? choosePull(pulls.data) : null;
    const prLink = pr ? link(`PR #${pr.number}`, pr.url || `${root}/pull/${pr.number}`) : null;
    if (!have(pulls)) stage("pr", "unavailable", "The list of implementation PRs could not be read.", [], [pulls]);
    else if (pr && pr.mergedAt) stage("pr", "done", `PR #${pr.number} was opened and has been merged.`, [prLink], [pulls], pr.user, pr.createdAt);
    else if (pr && pr.state === "open") stage("pr", "done", `PR #${pr.number} is open (latest commit ${short(pr.head)}${pr.draft ? ", draft" : ""}).`, [prLink], [pulls], pr.user, pr.createdAt);
    else if (pr) stage("pr", "failed", `PR #${pr.number} was closed without being merged.`, [prLink], [pulls], pr.user, pr.updatedAt);
    else {
      const last = own.filter((c) => ["started", "runner-failed", "runner-parked", "gate-retry"].includes(c.kind)).pop();
      if (last && last.kind === "gate-retry") stage("pr", "waiting", "The last attempt stopped at the local checks. The checks have been updated, so the implementation is waiting to be retried.", [link("Retry record", last.url)], [pulls, comments], operator, last.at);
      else if (last && last.kind === "started") stage("pr", "running", `The runner has started (branch factory/issue-${n}). There is no PR yet.`, [link("Start record", last.url)], [pulls, comments], operator, last.at);
      else if (last) stage("pr", "failed", last.kind === "runner-parked"
        ? `The implementation failed repeatedly, so automatic processing has stopped.${last.gate ? " It stopped at the local checks, so it is retried once when the checks are updated." : ""}`
        : "The runner could not open a PR.", [link("Failure record", last.url)], [pulls, comments], operator, last.at);
      else stage("pr", "waiting", `There is no PR from branch factory/issue-${n} yet.`, [], [pulls, comments]);
    }

    // Review and CI
    const upstream = have(pulls) ? "waiting" : "unknown";
    const noPr = have(pulls) ? "There is no implementation PR yet." : "The implementation PR cannot be confirmed, so this cannot be decided.";
    if (!pr) stage("review", upstream, noPr, [], []);
    else {
      const checks = snap.checks || {};
      const ci = have(checks) ? ciStatus(checks.data, options.ciChildren) : { state: "unavailable", url: "" };
      const verdict = reviewVerdict(pr.head, operator, (snap.prComments || {}).data, (snap.reviews || {}).data);
      const reviewRead = have(snap.prComments) && have(snap.reviews);
      const review = verdict ? verdict.kind : reviewRead ? "none" : "unavailable";
      const ciText = { pass: "passed", fail: "failed", running: "running", none: "not started yet", unavailable: "unavailable",
        children: `GitHub Actions is checking (${(ci.names || []).join(", ")}; the result comes from ${CI_CHECK} afterwards)`,
        inconclusive: `no result (${ci.conclusion || "unknown"})` }[ci.state];
      const reviewText = { approved: "approved", changes: "changes requested", none: "none yet", unavailable: "unavailable" }[review];
      const state = ci.state === "fail" || review === "changes" ? "failed"
        : ci.state === "pass" && review === "approved" ? "done"
          : ci.state === "unavailable" || review === "unavailable" ? "unavailable"
            : ci.state === "running" || ci.state === "children" ? "running" : ci.state === "inconclusive" ? "unknown" : "waiting";
      stage("review", state, `For the latest commit ${short(pr.head)} of PR #${pr.number}: CI (${CI_CHECK}): ${ciText}; independent review: ${reviewText}.`,
        [link(ci.state === "children" ? "GitHub Actions checks" : `CI (${CI_CHECK})`, ci.url), verdict ? link("Review verdict", verdict.url) : null],
        [pulls, checks, snap.prComments, snap.reviews], verdict ? verdict.user : "", verdict ? verdict.at : ci.at);
      // The two halves of this stage, each with its own account and time.
      view.review = {
        pr: pr.number, head: pr.head, ci: ci.state, ciText, ciUrl: ci.url || "", ciAt: ci.at || "",
        verdict: review, verdictText: reviewText, verdictUrl: verdict ? verdict.url : "", verdictAt: verdict ? verdict.at : "",
        reviewer: verdict ? verdict.user : "",
      };
    }

    // Merge
    const merged = Boolean(pr && pr.mergedAt && pr.mergeSha && pr.base === BASE_BRANCH);
    if (!pr) stage("merge", upstream, noPr, [], []);
    else if (merged) stage("merge", "done", `PR #${pr.number} was merged into ${BASE_BRANCH} (merge commit ${short(pr.mergeSha)}).`, [link(`Commit ${short(pr.mergeSha)}`, `${root}/commit/${pr.mergeSha}`)], [pulls], "", pr.mergedAt);
    else if (pr.state === "open") stage("merge", "waiting", `PR #${pr.number} has not been merged yet.`, [prLink], [pulls]);
    else if (pr.mergedAt) stage("merge", "unknown", `The merge target or merge commit of PR #${pr.number} cannot be confirmed.`, [prLink], [pulls]);
    else stage("merge", "failed", `PR #${pr.number} was closed without being merged.`, [prLink], [pulls], "", pr.updatedAt);

    // Dev and production verification
    for (const id of ["dev", "production"]) {
      const env = id === "dev" ? "the dev environment" : "the production environment";
      if (!merged) {
        stage(id, pr ? "waiting" : upstream, pr ? "Runs after the merge." : noPr, [], []);
        continue;
      }
      const rel = snap.release || { deployments: {}, entries: [] };
      if (!have(rel.deployments)) {
        stage(id, "unavailable", "The release deployment records could not be read.", [], [rel.deployments]);
        continue;
      }
      const found = releaseState(rel.entries, id);
      const sources = [rel.deployments, found.stale ? { stale: true, at: found.at } : null];
      const where = found.run ? `release run ${found.run.id} (commit ${short(found.sha)})` : "";
      const batch = found.sha && found.sha !== pr.mergeSha
        ? ` A comparison confirms that this commit contains merge commit ${short(pr.mergeSha)}.` : "";
      const when = found.job ? found.job.at : "";
      const evidence = found.job ? [link(`${id === "dev" ? RELEASE.devJob : RELEASE.productionJob} job`, found.job.url),
        batch ? link("Commit comparison", `${root}/compare/${pr.mergeSha}...${found.sha}`) : null] : [];
      if (found.state === "done") {
        // A finished job of a finished run does not change any more: an unreadable list of newer deployments
        // takes nothing away from it.
        stage(id, "done", `In ${where}, ${id === "dev" ? "deployment and verification" : "deployment"} on ${env} succeeded.${batch}`, evidence, [], ACTIONS_NAME, when);
        if (id === "production") view.final = true;
      } else if (found.state === "failed") stage(id, "failed", `In ${where}, the job for ${env} failed.`, evidence, sources, ACTIONS_NAME, when);
      else if (found.state === "running") stage(id, "running", `In ${where}, the job for ${env} is running.`, evidence, sources, ACTIONS_NAME, when);
      else if (found.state === "waiting") stage(id, "waiting", `In ${where}, the job for ${env} is waiting for approval to start.`, evidence, sources);
      else if (found.state === "unknown") stage(id, "unknown", `The job for ${env} in ${where} did not end in a result that confirms success (${found.job.conclusion || "unknown"}).`, evidence, sources);
      else if (found.incomplete) stage(id, "unavailable", "Some release runs after the merge could not be read, so this cannot be decided.", [], [rel.deployments]);
      else stage(id, "waiting", found.attempts
        ? `There are release runs that contain the merge, but the job for ${env} did not run (skipped).`
        : `No ${id === "dev" ? "" : "dev verification and "}deployment to ${env} is recorded yet for a commit that contains the merge.`, [], sources);
    }

    const earlier = view.stages.filter((s) => s.stale).map((s) => s.checkedAt);
    view.readAt = earlier.length ? Math.min(...earlier) : 0; // oldest earlier read that is still shown
    const position = view.stages.findIndex((s) => s.state !== "done");
    view.position = position < 0 ? view.stages.length : position + 1;
    view.current = position < 0 ? null : view.stages[position];
    view.summary = position < 0 ? "Confirmed through production verification."
      : `Current position: ${position + 1}/${view.stages.length} ${view.current.label} (${view.current.stateLabel})`;

    // What the request contains: the selected capabilities from the spec, the manifest and procedures from the files in the PR's commit.
    const artifactView = (name) => {
      const path = ARTIFACTS[name];
      const res = (snap.artifacts || {})[name];
      if (!pr || !pr.head) {
        return have(pulls) ? { state: "absent", path, text: "Not generated (there is no implementation PR yet)" }
          : { state: "unavailable", path, text: "Unavailable (the implementation PR cannot be confirmed)" };
      }
      const source = { label: `${path} at commit ${short(pr.head)} of PR #${pr.number}`, url: `${root}/blob/${pr.head}/${path}` };
      if (!have(res)) return { state: "unavailable", path, text: `Unavailable (${failureText(res && res.error) || "not read"})` };
      if (!res.data.present) return { state: "absent", path, text: `Not generated (commit ${short(pr.head)} of PR #${pr.number} has no ${path})` };
      if (!res.data.valid) return { state: "invalid", path, text: `${path} exists but cannot be read as JSON`, source };
      return Object.assign({ state: "present", path, source }, res.data.value);
    };
    const manifest = artifactView("manifest");
    const sameSet = (a, b) => a.length === b.length && a.every((id) => b.includes(id));
    view.content = {
      // Does the generated manifest name exactly the capabilities the spec selected? null: cannot be compared.
      matchesSelection: specDone && manifest.state === "present" ? sameSet(spec.capabilities, manifest.capabilities) : null,
      spec: specDone ? { state: "recorded", capabilities: spec.capabilities, procedures: spec.procedures, source: link(`Spec in Issue #${n}`, view.issue.url) }
        : { state: spec.form ? "pending" : "unknown", text: spec.form ? "Before the spec is written" : "Unconfirmed (the spec record cannot be confirmed)", capabilities: [], procedures: [] },
      manifest,
      service: artifactView("service"),
    };
    return view;
  }

  /** Milliseconds until the next automatic read: spreads what is left of the anonymous quota until it resets. */
  function nextDelay(view, nowMs, failures, snapshot) {
    const limited = view.rateLimit;
    // The portal's own snapshot costs no quota: it is read again soon, while GitHub is left alone until the reset.
    if (limited && snapshot) return SNAPSHOT_DELAY_MS;
    if (limited) return Math.min(MAX_DELAY_MS * 2, Math.max(60 * 1000, (limited.resetAt || nowMs + BASE_DELAY_MS) - nowMs + 5000));
    if (view.errors.length) return Math.min(MAX_DELAY_MS, BASE_DELAY_MS * Math.pow(2, Math.min(failures || 1, 4)));
    const rate = view.rate;
    if (!rate) return BASE_DELAY_MS;
    const untilReset = Math.max(0, rate.resetAt - nowMs);
    const budget = rate.remaining - RATE_RESERVE;
    if (budget <= 0) return Math.min(MAX_DELAY_MS * 2, untilReset + 5000);
    return Math.min(MAX_DELAY_MS, Math.max(BASE_DELAY_MS, Math.ceil((Math.max(view.calls, 1) * untilReset) / budget)));
  }

  async function sha256Prefix(value) {
    const bytes = new TextEncoder().encode(value);
    const hash = await globalThis.crypto.subtle.digest("SHA-256", bytes);
    return Array.from(new Uint8Array(hash)).map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 12);
  }

  function parseIssueParam(search) {
    const value = new URLSearchParams(search || "").get("issue");
    return value && /^[1-9]\d{0,6}$/.test(value) ? Number(value) : value === null ? null : NaN;
  }

  // ---------------------------------------------------------------- page

  function start(env) {
    const doc = env.document;
    const config = env.config || {};
    const repo = config.repo;
    const operator = config.operator;
    const app = doc.getElementById("app");
    const heading = doc.getElementById("title");
    if (!app || !heading) return undefined; // another page (the monitor) uses this file as its collector only
    const storage = env.storage;

    function el(tag, attrs, children) {
      const node = doc.createElement(tag);
      for (const [key, value] of Object.entries(attrs || {})) {
        if (key === "text") node.textContent = value;
        else if (value !== false && value !== null && value !== undefined) node.setAttribute(key, value === true ? "" : value);
      }
      for (const child of children || []) if (child) node.append(child);
      return node;
    }
    const external = (item) => (typeof item.url === "string" && item.url.startsWith(`https://github.com/${repo}/`)
      ? el("a", { href: item.url, target: "_blank", rel: "noopener noreferrer", text: item.label })
      : el("span", { text: item.label }));
    // Published snapshots (optional): every readable copy of the file. A missing or unreadable one only means
    // "live data only". Sources are the portal's own origin and this repository's public data branch.
    const published = async (name) => {
      const sources = (Array.isArray(config.dataUrls) ? config.dataUrls : []).filter((base) => typeof base === "string"
        && (base.startsWith("/") || base.startsWith(`https://raw.githubusercontent.com/${repo}/`)));
      const read = async (base) => {
        try {
          const res = await env.fetch(base + name, { cache: "no-cache" });
          return res.ok ? await res.json() : null;
        } catch (error) {
          return null;
        }
      };
      return (await Promise.all(sources.map(read))).filter(Boolean);
    };
    const time = (ms) => new Date(ms).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
    const day = (iso) => (iso ? new Date(iso).toLocaleString("en-GB", { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "");
    const load = (key) => {
      try {
        return JSON.parse(storage.getItem(key) || "null");
      } catch (error) {
        return null;
      }
    };
    const save = (key, value) => {
      try {
        storage.setItem(key, JSON.stringify(value));
      } catch (error) { /* storage is optional */ }
    };
    const numberForm = () => el("form", { action: DETAIL_PATH, class: "open-by-number" }, [
      el("label", { for: "issueNumber", text: "Open by Issue number" }),
      el("input", { id: "issueNumber", name: "issue", type: "number", min: "1", max: "9999999", required: true, inputmode: "numeric" }),
      el("button", { type: "submit", text: "Open" }),
    ]);

    async function showList(message) {
      heading.textContent = "Request progress";
      doc.title = "Request progress";
      const key = `factory-dashboard:2:${repo}:list`;
      const cached = load(key);
      const stored = cached && Number.isFinite(cached.at) && Array.isArray(cached.items) ? cached : null;
      const snapshot = (await published("index.json")).map((payload) => readSnapshotIndex(payload, repo))
        .filter(Boolean).sort((x, y) => y.at - x.at)[0] || null;
      const fresh = (source, minutes) => Boolean(source) && env.now() - source.at < minutes * 60 * 1000;
      // A recent published list or a list this browser read a moment ago is enough: no GitHub read is spent on it.
      let source = fresh(snapshot, 10) ? snapshot : fresh(stored, 5) ? stored : null;
      let problem = "";
      if (!source) {
        app.replaceChildren(el("p", { class: "state", role: "status", text: "Loading the list of requests from GitHub." }));
        const tracker = createTracker({ repo, operator, issue: 0, fetch: env.fetch, now: env.now, digest: sha256Prefix });
        const result = await tracker.listRequests();
        if (result.data) {
          source = { at: env.now(), items: result.data };
          save(key, source);
        } else {
          source = [snapshot, stored].filter(Boolean).sort((x, y) => y.at - x.at)[0] || null;
          problem = `The list could not be read from GitHub: ${failureText(result.error)}.`
            + (result.error.kind === "rate" && result.error.resetAt ? ` Open this page again after ${time(result.error.resetAt)}.` : "")
            + (source ? ` Showing the list as of ${day(source.at)}.` : "");
        }
      }
      const items = source ? source.items : null;
      const parts = [];
      if (message) parts.push(el("p", { class: "notice", role: "alert", text: message }));
      if (problem) parts.push(el("p", { class: "notice", role: "alert", text: problem }));
      if (items && items.length) {
        parts.push(el("ul", { class: "requests" }, items.map((item) => el("li", {}, [
          el("a", { href: `${DETAIL_PATH}?issue=${item.number}`, text: `#${item.number} ${displayTitle(item.number, item.title)}` }),
          el("span", { class: "meta", text: `${item.state === "open" ? "open" : "closed"} · ${day(item.createdAt)}` }),
        ]))));
      } else if (items) parts.push(el("p", { class: "state", text: `There is no ${APP_LABEL} Issue yet.` }));
      parts.push(numberForm());
      parts.push(el("p", { class: "meta" }, [external({ label: `See the ${APP_LABEL} Issues on GitHub`, url: `https://github.com/${repo}/issues?q=${encodeURIComponent(`is:issue label:${APP_LABEL}`)}` })]));
      app.replaceChildren(...parts);
    }

    function names(list, catalog) {
      return list.map((id) => (catalog[id] ? `${catalog[id]} (${id})` : id));
    }

    function contentSection(content, catalog) {
      const row = (term, value, source) => [
        el("dt", { text: term }),
        el("dd", {}, [
          Array.isArray(value) ? el("ul", {}, value.map((v) => el("li", { text: v }))) : el("span", { text: value }),
          source ? el("span", { class: "source" }, [doc.createTextNode("Source: "), external(source)]) : null,
        ]),
      ];
      const list = (items, empty) => (items.length ? items : empty);
      const rows = [];
      const spec = content.spec;
      if (spec.state === "recorded") {
        rows.push(...row("Selected capabilities", list(names(spec.capabilities, catalog), "The spec records no selected capabilities"), spec.source));
        if (spec.procedures.length) rows.push(...row("Procedures recorded in the spec", spec.procedures.map((id) => (PROCEDURE_NAMES[id] ? `${PROCEDURE_NAMES[id]} (${id})` : id)), spec.source));
      } else rows.push(...row("Selected capabilities", spec.text));
      const m = content.manifest;
      if (m.state === "present") {
        rows.push(...row("Government manifest", [
          `App name: ${english(m.appName, "recorded in Japanese; see the source") || "not stated"}`,
          `Capabilities: ${list(names(m.capabilities, catalog), ["not stated"]).join(", ")}`
            + (content.matchesSelection === null ? "" : content.matchesSelection ? " (matches the selection in the spec)" : " (does not match the selection in the spec)"),
          `Procedures: ${list(m.programs, ["not stated"]).join(", ")}`,
          m.tools.length ? `Operations for AI agents: ${m.tools.join(", ")}` : null,
          ...m.settings.map((item) => `Setting ${item.key}: ${english(item.value, "recorded in Japanese; see the source")}`),
        ].filter(Boolean), m.source));
      } else rows.push(...row("Government manifest", m.text, m.source));
      const s = content.service;
      if (s.state === "present") rows.push(...row("Resident procedures (API declaration)", list(s.procedures.map((id) => `${PROCEDURE_NAMES[id] || english(s.titles[id], "") || id} (${id})`), "not stated"), s.source));
      else rows.push(...row("Resident procedures (API declaration)", s.text, s.source));
      return el("section", { class: "panel" }, [el("h2", { text: "What this request contains" }), el("dl", { class: "content" }, rows)]);
    }

    function render(view, status, catalog) {
      const title = view.issue ? view.issue.title || `Issue #${view.issueNumber}` : `Issue #${view.issueNumber}`;
      heading.textContent = title;
      doc.title = `#${view.issueNumber} ${title}`;
      const parts = [el("p", { class: "back" }, [el("a", { href: DETAIL_PATH, text: "← All requests" })])];
      if (view.issue) {
        parts.push(el("p", { class: "meta" }, [
          doc.createTextNode(`Issue #${view.issueNumber} · ${view.issue.user} · ${day(view.issue.createdAt)} · ${view.issue.state === "open" ? "open" : "closed"} · `),
          external({ label: "Open on GitHub", url: view.issue.url }),
        ]));
      }
      if (view.problem) parts.push(el("p", { class: "notice", role: "alert", text: view.problemText }));
      const shown = view.readAt ? ` Showing what was read at ${time(view.readAt)}.` : "";
      if (view.rateLimit) {
        const until = view.rateLimit.resetAt ? ` After ${time(view.rateLimit.resetAt)} it is read from GitHub directly again.` : "";
        parts.push(el("p", { class: "notice", role: view.stages.length ? "status" : "alert", text:
          "GitHub's limit for reads without sign-in (60 an hour from one network) has been reached."
          + (view.stages.length ? shown + (status.snapshot ? " The readings the portal publishes are read again about every minute." : "") + until
            : `${until} Until then the links below open the same records on GitHub.`) }));
      } else if (view.errors.length && !view.problem) {
        parts.push(el("p", { class: "notice", role: "alert", text:
          `Some of it could not be read (${[...new Set(view.errors.map((e) => `${e.label}: ${failureText(e)}`))].join("; ")}). A stage that could not be read shows Unavailable or what was read before.${shown}` }));
      }
      if (view.stages.length) {
        parts.push(el("p", { class: "summary", role: "status", text: view.summary }));
        if (view.note) parts.push(el("p", { class: "meta", text: view.note }));
        parts.push(el("ol", { class: "stages" }, view.stages.map((s, index) => el("li", { "data-state": s.state, "aria-current": view.current && view.position === index + 1 ? "step" : false }, [
          el("div", { class: "stage-head" }, [el("h2", { text: s.label }), el("span", { class: "badge", text: s.stateLabel })]),
          el("p", { class: "detail", text: s.detail }),
          s.stale && view.at - s.checkedAt > RECENT_MS ? el("p", { class: "stale", text: `Read at ${time(s.checkedAt)}.` }) : null,
          s.evidence.length ? el("p", { class: "evidence" }, [doc.createTextNode("Evidence: "), ...s.evidence.flatMap((e, i) => [i ? doc.createTextNode(" · ") : null, external(e)])]) : null,
        ]))));
      }
      if (view.content) parts.push(contentSection(view.content, catalog));
      parts.push(el("div", { class: "refresh" }, [
        el("p", { class: "meta", id: "refreshState", role: "status", text: status.text }),
        el("button", { type: "button", id: "refresh", text: "Refresh now", disabled: status.busy }),
      ]));
      parts.push(el("p", { class: "meta direct" }, [doc.createTextNode("Check directly on GitHub: "), ...view.links.flatMap((l, i) => [i ? doc.createTextNode(" · ") : null, external(l)])]));
      app.replaceChildren(...parts);
      doc.getElementById("refresh").addEventListener("click", () => env.refresh());
    }

    async function showIssue(issue) {
      const key = `factory-dashboard:1:${repo}#${issue}`;
      const limitKey = `factory-dashboard:1:${repo}:limit`;
      const tracker = createTracker({
        repo, operator, issue, fetch: env.fetch, now: env.now, digest: sha256Prefix, known: load(key) || {},
        limitedUntil: Number(load(limitKey)) || 0,
      });
      let catalog = {};
      let timer = null;
      let dueAt = 0;
      let failures = 0;
      let busy = false;
      let last = null;
      env.fetch(config.catalogUrl).then((res) => (res.ok ? res.json() : null)).then((data) => {
        for (const cap of (data && data.capabilities) || []) if (cap && ID.test(cap.id || "")) catalog[cap.id] = text(cap.name, 120);
        if (last && !busy) render(last.view, last.status, catalog);
      }).catch(() => { catalog = {}; });

      async function refresh() {
        if (busy) return;
        busy = true;
        env.clearTimeout(timer);
        if (last) render(last.view, { text: "Loading.", busy: true, snapshot: last.status.snapshot }, catalog);
        else {
          heading.textContent = `Issue #${issue}`;
          app.replaceChildren(el("p", { class: "state", role: "status", text: "Loading from GitHub." }));
        }
        // Every copy is offered; per value the newest read wins (seed keeps what is newer).
        const snapshots = (await published(`issue-${issue}.json`)).map((payload) => readSnapshot(payload, repo, issue)).filter(Boolean);
        snapshots.forEach((known) => tracker.seed(known));
        const snapshot = snapshots.length > 0;
        const view = derive(await tracker.collect(), { repo, operator, ciChildren: config.ciChildren });
        save(key, tracker.known);
        save(limitKey, view.limitedUntil);
        failures = view.errors.length ? failures + 1 : 0;
        busy = false;
        const status = { busy: false, snapshot, text: `Last checked ${time(view.at)}` };
        if (view.final) status.text += view.problem ? "" : " · Confirmed through production verification, so automatic refresh has stopped.";
        else {
          const delay = nextDelay(view, env.now(), failures, snapshot);
          dueAt = env.now() + delay;
          status.text += ` · Next automatic refresh around ${time(dueAt)} (only while this page is shown)`;
          timer = env.setTimeout(() => (doc.hidden ? null : refresh()), delay);
        }
        last = { view, status };
        render(view, status, catalog);
      }
      env.refresh = refresh;
      doc.addEventListener("visibilitychange", () => {
        if (!doc.hidden && dueAt && env.now() >= dueAt && last && !last.view.final) refresh();
      });
      await refresh();
    }

    const issue = parseIssueParam(env.search);
    if (issue === null) return showList("");
    if (Number.isNaN(issue)) return showList("The issue= part of the URL must be an Issue number.");
    return showIssue(issue);
  }

  const api = {
    STAGES, STATE_LABEL, RELEASE, ARTIFACTS, CI_CHECK, CI_CHILDREN, createTracker, derive, nextDelay, specText, parseIssueParam,
    readSnapshot, readSnapshotIndex, start, failureText, displayTitle, english, cancelled, digest: sha256Prefix, ACTIONS_NAME, DETAIL_PATH,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (typeof window !== "undefined" && typeof document !== "undefined") {
    window.FactoryDashboard = api;
    let storage = { getItem: () => null, setItem: () => {} };
    try {
      storage = window.sessionStorage || storage;
    } catch (error) { /* blocked storage: the page works without it */ }
    const env = {
      document, config: window.FACTORY_PORTAL_CONFIG, search: window.location.search, storage,
      fetch: (url, init) => window.fetch(url, init), now: () => Date.now(),
      setTimeout: (fn, ms) => window.setTimeout(fn, ms), clearTimeout: (id) => window.clearTimeout(id),
    };
    start(env);
  }
})();
