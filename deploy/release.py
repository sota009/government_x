#!/usr/bin/env python3
"""Guards for the two-stage (dev -> production) Cloudflare Pages release.

Standard library only. Called from .github/workflows/release.yml and runnable
locally. It reads GitHub through `gh api` (read-only), git history through
`git`, uploads through a pinned `wrangler pages deploy`, and sends plain HTTPS
GET requests to the two site URLs. It never calls the Cloudflare API itself.

Subcommands
  plan        decide the mode: waiting / skipped / release
  candidate   check the commit, collect every PR since production and
              resolve what each of them must show on the dev site
  stage       copy app/ into a clean directory and print its digest
  bundle-api  only when app/service.json declares the government API: copy the
              reviewed shared runtime (gov_api/) once and print its digest
  api         migrate the D1 database, deploy the Worker of one environment and
              prove it: commit-bound /health, applied migrations, smoke client
  deploy      deploy the staged site to one environment and confirm it
  verify      run the resolved per-PR checks against the dev site

An app without app/service.json is a plain static site: `bundle-api` reports
api=false, `api` is never run and none of the GOV_* settings is read.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from gov_api.contract import service_config_text  # noqa: E402  (the one definition of the declaration)
from runner.service_contract import (  # noqa: E402
    API_CAPABILITY,
    SERVICE_FILE,
    ContractError,
    Route,
    parse_service,
    read_route,
)

DEV, PRODUCTION = "dev", "production"
ENV_PREFIX = {DEV: "DEV", PRODUCTION: "PROD"}
SHARED_VARS = ("CLOUDFLARE_ACCOUNT_ID", "CF_ACCESS_TEAM_DOMAIN")
# The check that proves a commit was verified: job "factory-ci" of the regular
# CI workflow. RELEASE_REQUIRED_CHECK overrides the name only if it changes.
DEFAULT_REQUIRED_CHECK = "factory-ci"
REQUIRED_CHECK_APP = "github-actions"
WRANGLER = "wrangler@4.171.0"
VERSION_FILE = "demo-version.json"
CHECKS_DIR = "deploy/release-checks"
USER_AGENT = "demo-deploy-probe/1"

ALLOWED_EXTENSIONS = frozenset(
    ".html .css .js .mjs .json .svg .png .jpg .jpeg .gif .webp .avif .ico "
    ".txt .woff .woff2 .webmanifest".split()
)
FACTORY_ALLOWED_EXTENSIONS = ALLOWED_EXTENSIONS | frozenset({".jsonl", ".webm"})
FACTORY_SRC = Path("gov/demo")
DEFAULT_FACTORY_PROJECT = "clearpath-factory"
DEFAULT_FACTORY_URL = f"https://{DEFAULT_FACTORY_PROJECT}.pages.dev"
FACTORY_VARS = ("FACTORY_DEMO_PAGES_PROJECT", "FACTORY_DEMO_URL")
FACTORY_REQUIRED_VARS = ("CLOUDFLARE_ACCOUNT_ID",)
_DEV_SHARE_SEGMENT = "_dev_" + "share"
# Pages control files change routing, headers or run server-side code. The
# site is plain static assets, so none of them is accepted from app/.
FORBIDDEN_NAMES = frozenset(
    {"_worker.js", "_routes.json", "_headers", "_redirects", VERSION_FILE}
)
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_FILES = 20000
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_PRS = 30
MAX_CHECKS_PER_PR = 20
MAX_APP_COMMITS = 300
MAX_DEPLOYMENT_PAGES = 20
MAX_ISSUES_PER_PR = 5

# Events that start a release without a person. A finished CI run counts only
# if it is the push build of main in this repository, run from this file.
AUTOMATIC_EVENTS = ("workflow_run", "schedule")
CI_WORKFLOW = ".github/workflows/pr-checks.yml"
# Who may write the issue a pull request is verified against.
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
# The acceptance line the intake writes under "## 完了条件" from the request
# (intake/formatter.py VERIFY_LINE). Only this fixed sentence is turned into a
# check; free text is never interpreted.
ACCEPTANCE_HEADING = re.compile(r"(?m)^## 完了条件[ \t]*$")
ACCEPTANCE_LINE = re.compile(
    r"^\s*(?:[-*+]\s+)?(?:\[[ xX]\]\s+)?(?:\d{1,3}[.)]\s+)?"
    r"トップページのHTMLに「([^「」]+)」がそのまま書かれ、画面に表示される。?\s*$"
)

# An incident issue of resilience/ (line 1) and the pull requests it repairs (line 2).
INCIDENT_LINE = re.compile(r"^<!-- factory-incident v=1 key=[0-9a-f]{12} class=app workflow=[a-z0-9-]{1,40} "
                           r"run=\d{1,15} sha=[0-9a-f]{40} -->$")
REPAIR_LINE = re.compile(r"^<!-- factory-repairs prs=(\d{1,7}(?:,\d{1,7}){0,9}) -->$")

_ISSUE_LIST = r"\b[:\s]+((?:#\d+)(?:\s*(?:,|and)?\s*#\d+)*)"
_CLOSING = r"close[sd]?|fix(?:e[sd])?|resolve[sd]?"
ISSUE_REF = re.compile(rf"\b(?:{_CLOSING}|refs?){_ISSUE_LIST}", re.IGNORECASE)
CLOSING_REF = re.compile(rf"\b(?:{_CLOSING}){_ISSUE_LIST}", re.IGNORECASE)
ACCOUNT_ID = re.compile(r"^[0-9a-f]{32}$")
PROJECT_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,56}[a-z0-9])?$")
TEAM_DOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.cloudflareaccess\.com$")
SHA = re.compile(r"^[0-9a-f]{40}$")
HOSTNAME = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
PAGES_URL = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.pages\.dev\b")
CHECK_PATH = re.compile(r"^/[A-Za-z0-9._~/-]*$")


# ---- the government API (Cloudflare Worker + D1), shipped only for an app that declares it ----
API_SOURCE = "gov_api"
API_ENTRY, API_SMOKE, API_MIGRATIONS = "worker.mjs", "smoke.mjs", "migrations"
API_VERSION_FILE = "release.json"
API_EXTENSIONS = frozenset({".mjs", ".js", ".json", ".sql"})
# Never part of the runtime: tests, local tooling and anything that configures wrangler itself.
API_SKIPPED_DIRS = frozenset({"tests", "test", "local", "node_modules", "docs", "examples", "__pycache__"})
API_SKIPPED_FILES = re.compile(r"^(?:wrangler\.(?:toml|jsonc?)|package(?:-lock)?\.json|.*\.test\.m?js)$")
MAX_API_FILES = 200
MIGRATION_NAME = re.compile(r"^[0-9]{4}_[A-Za-z0-9_-]{1,80}\.sql$")
D1_BINDING = "DB"
COMPATIBILITY_DATE = "2025-09-01"
# The names are fixed (provisioning: issue #51): a job can only ever touch the Worker and the database of its own
# environment, and the D1 database carries the Worker's name.
API_WORKERS = {DEV: "government-x-agent-dev", PRODUCTION: "government-x-agent-prod"}
API_VARS = ("GOV_API_WORKER", "GOV_API_URL", "GOV_D1_DATABASE_ID")
API_TOKENS = ("GOV_DEMO_AGENT_TOKEN_A", "GOV_DEMO_AGENT_TOKEN_B")
API_DEPLOY_TOKENS = ("GOV_API_DEPLOY_TOKEN", "CLOUDFLARE_API_TOKEN")  # the dedicated one wins
D1_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
DEMO_TOKEN = re.compile(r"^[\x21-\x7e]{32,256}$")  # what the Worker accepts
WORKERS_DEV_URL = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.workers\.dev\b")
HEALTH_PATH = "/health"
SMOKE_TIMEOUT = 300

Fetch = Callable[..., tuple[int, str, bytes]]
Sleep = Callable[[float], None]


class GuardError(Exception):
    """A condition that must stop the deployment."""


class Skip(Exception):
    """Nothing to release for this commit: the run ends green without deploying."""


# ---------------------------------------------------------------- reporting


def emit_output(**values: object) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    for key, value in values.items():
        text = str(value)
        if "\n" in text or "\r" in text:
            raise GuardError(f"output {key} must be a single line")
        print(f"{key}={text}")
        if path:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(f"{key}={text}\n")


def summarize(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text.rstrip("\n") + "\n\n")


def cell(value: object) -> str:
    """Make a value safe inside one Markdown table cell."""
    return str(value).replace("|", "/").replace("\r", " ").replace("\n", " ")


# ------------------------------------------------------------ configuration


@dataclass(frozen=True)
class Target:
    """One Cloudflare Pages environment."""

    name: str
    project: str
    url: str

    @property
    def host(self) -> str:
        return site_host(self.url)


def required_check(env: Mapping[str, str]) -> str:
    return env.get("RELEASE_REQUIRED_CHECK", "") or DEFAULT_REQUIRED_CHECK


def target_vars(name: str) -> tuple[str, str]:
    prefix = ENV_PREFIX[name]
    return f"{prefix}_PAGES_PROJECT", f"{prefix}_URL"


def missing_vars(env: Mapping[str, str], names: tuple[str, ...]) -> list[str]:
    wanted = list(SHARED_VARS)
    for name in names:
        wanted.extend(target_vars(name))
    return [var for var in wanted if not env.get(var, "").strip()]


def validate_site_url(url: str) -> urllib.parse.SplitResult:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise GuardError("site URL must start with https://")
    try:
        port = parts.port
    except ValueError:
        raise GuardError("site URL has an invalid port") from None
    if not parts.hostname or parts.username or parts.password or port:
        raise GuardError("site URL must be a plain https host without credentials or port")
    if not HOSTNAME.match(parts.hostname):
        raise GuardError("site URL must use a DNS host name (not an IP address or a bare name)")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise GuardError("site URL must be the site root (no path, query or fragment)")
    return parts


def site_host(url: str) -> str:
    """Validate the site URL and return its host name (never None)."""
    host = validate_site_url(url).hostname
    if host is None:  # unreachable after validation; narrows the type
        raise GuardError("site URL has no host")
    return host


def load_target(env: Mapping[str, str], name: str) -> Target:
    project_var, url_var = target_vars(name)
    project, url = env.get(project_var, ""), env.get(url_var, "")
    if not PROJECT_NAME.match(project):
        raise GuardError(f"{project_var} must be an existing Pages project name (a-z, 0-9, -)")
    try:
        validate_site_url(url)
    except GuardError as error:
        raise GuardError(f"{url_var}: {error}") from None
    return Target(name, project, url)


def check_distinct(dev: Target, production: Target) -> None:
    """The two environments must never share a project or a host."""
    if dev.project == production.project:
        raise GuardError("DEV_PAGES_PROJECT and PROD_PAGES_PROJECT must be different projects")
    a, b = dev.host, production.host
    # x.pages.dev and <alias>.x.pages.dev are one Pages project; custom
    # domains such as dev.example.org and example.org are separate sites.
    alias = (b.endswith(".pages.dev") and a.endswith("." + b)) or (a.endswith(".pages.dev") and b.endswith("." + a))
    if a == b or alias:
        raise GuardError("DEV_URL and PROD_URL must be different sites")


def load_config(env: Mapping[str, str], names: tuple[str, ...]) -> dict[str, Target]:
    """Validate the shared settings and the named environments.

    Whenever both environments are configured they are compared, even if only
    one of them is about to be used.
    """
    missing = missing_vars(env, names)
    if missing:
        raise GuardError("repository variables not set: " + ", ".join(missing))
    if not ACCOUNT_ID.match(env.get("CLOUDFLARE_ACCOUNT_ID", "")):
        raise GuardError("CLOUDFLARE_ACCOUNT_ID must be the 32-character hex account id")
    if not TEAM_DOMAIN.match(env.get("CF_ACCESS_TEAM_DOMAIN", "")):
        raise GuardError("CF_ACCESS_TEAM_DOMAIN must look like <team>.cloudflareaccess.com")
    check = env.get("RELEASE_REQUIRED_CHECK", "")
    if check != check.strip() or not check.isprintable():
        raise GuardError("RELEASE_REQUIRED_CHECK must be the exact one-line name of the required check")
    targets = {name: load_target(env, name) for name in names}
    both = {
        name: targets.get(name) or load_target(env, name)
        for name in (DEV, PRODUCTION)
        if name in targets or all(env.get(var, "").strip() for var in target_vars(name))
    }
    if len(both) == 2:
        check_distinct(both[DEV], both[PRODUCTION])
    return targets


def trigger_problem(env: Mapping[str, str]) -> str:
    """Why a finished CI run must not start a release ('' if it may).

    The workflow_run event also fires for failed runs, for pull requests from
    forks and for any workflow that borrows the name. TRIGGER_SHA is the commit
    CI verified; it must be the commit of this run (SHA), which is the head of
    main when the event fired, so a superseded commit is never released.
    """
    expected = {
        "TRIGGER_PATH": CI_WORKFLOW,
        "TRIGGER_CONCLUSION": "success",
        "TRIGGER_EVENT": "push",
        "TRIGGER_BRANCH": "main",
        "TRIGGER_REPOSITORY": env.get("REPO", ""),
        "TRIGGER_SHA": env.get("SHA", ""),
    }
    for name, want in expected.items():
        if not want or env.get(name, "") != want:
            return f"the CI run is not a successful build of the current main commit of this repository ({name})"
    return ""


def plan(env: Mapping[str, str], event: str, app_dir: Path) -> tuple[str, list[str]]:
    """Return (mode, reasons). mode is 'waiting', 'skipped' or 'release'.

    Automatic runs wait quietly until both environments are set up; the
    scheduled run picks the release up once they are. A run started by a
    person fails instead, so the missing settings are visible.
    """
    if event not in (*AUTOMATIC_EVENTS, "workflow_dispatch"):
        raise GuardError(f"unsupported event: {event}")
    if event == "workflow_run" and (problem := trigger_problem(env)):
        return "skipped", [problem]
    names = (DEV, PRODUCTION)
    reasons = []
    if not (app_dir / "index.html").is_file():
        reasons.append(f"{app_dir.name}/index.html does not exist yet")
    missing = missing_vars(env, names)
    if missing:
        reasons.append("repository variables not set: " + ", ".join(missing))
    if reasons:
        if event in AUTOMATIC_EVENTS:
            return "waiting", reasons
        raise GuardError("a release was requested but is not possible yet: " + "; ".join(reasons))
    load_config(env, names)
    return "release", []


# ------------------------------------------------------------ GitHub facts


class Repo:
    """Read-only view of the repository: GitHub through gh, history through git."""

    def __init__(self, name: str, cwd: Path) -> None:
        self.name = name
        self.cwd = cwd

    def api(self, path: str) -> Any:
        proc = subprocess.run(["gh", "api", f"repos/{self.name}/{path}"],
                              capture_output=True, text=True, cwd=self.cwd)
        if proc.returncode != 0:
            raise GuardError(f"GitHub request failed: {path}: {proc.stderr.strip()[-300:]}")
        return json.loads(proc.stdout)

    def is_ancestor(self, older: str, newer: str) -> bool:
        proc = subprocess.run(["git", "merge-base", "--is-ancestor", older, newer],
                              capture_output=True, text=True, cwd=self.cwd)
        if proc.returncode not in (0, 1):
            raise GuardError(f"git could not compare {older} and {newer}: {proc.stderr.strip()[-300:]}")
        return proc.returncode == 0

    def app_commits(self, base: str | None, sha: str) -> list[str]:
        """Commits after base (or all of history), up to sha, that changed anything under app/."""
        return self._commits(base, sha, "app")

    def api_commits(self, base: str | None, sha: str) -> list[str]:
        """The same for the shared API runtime (gov_api/): what an app that declares the API also ships."""
        return self._commits(base, sha, API_SOURCE)

    def declared_api_at(self, sha: str) -> bool:
        """True when that commit's app carried the declaration, i.e. a release of it shipped the runtime too."""
        return subprocess.run(["git", "cat-file", "-e", f"{sha}:app/{SERVICE_FILE}"],
                              capture_output=True, cwd=self.cwd).returncode == 0

    def _commits(self, base: str | None, sha: str, path: str) -> list[str]:
        proc = subprocess.run(["git", "rev-list", f"{base}..{sha}" if base else sha, "--", path],
                              capture_output=True, text=True, cwd=self.cwd)
        if proc.returncode != 0:
            raise GuardError(f"git could not list {path} changes: {proc.stderr.strip()[-300:]}")
        return proc.stdout.split()


def parse_prs(text: str) -> list[int]:
    """'12, #15 12' -> [12, 15]. Anything that is not a PR number is an error."""
    numbers: list[int] = []
    for token in re.split(r"[\s,]+", (text or "").strip()):
        if not token:
            continue
        if not re.fullmatch(r"#?[1-9][0-9]{0,8}", token):
            raise GuardError(f"not a pull request number: {token[:20]!r}")
        number = int(token.lstrip("#"))
        if number not in numbers:
            numbers.append(number)
    if not numbers:
        raise GuardError("no pull request was selected for the release")
    if len(numbers) > MAX_PRS:
        raise GuardError(f"more than {MAX_PRS} pull requests in one release")
    return sorted(numbers)


def referenced_issues(text: str | None, pattern: re.Pattern[str] = ISSUE_REF) -> list[int]:
    found: list[int] = []
    for match in pattern.finditer(text or ""):
        for number in re.findall(r"#(\d+)", match.group(1)):
            if int(number) not in found:
                found.append(int(number))
    return found


def is_merged_into_main(pull: Mapping[str, Any], repo_name: str, base: str = "main") -> bool:
    base_info = pull.get("base") or {}
    return bool(
        pull.get("merged_at")
        and pull.get("merge_commit_sha")
        and base_info.get("ref") == base
        and (base_info.get("repo") or {}).get("full_name") == repo_name
    )


def verify_checks(check_runs: list, required: str, app: str = REQUIRED_CHECK_APP,
                  total: int | None = None) -> str:
    """Require the named check, issued by the expected app, to have succeeded.

    An unrelated success, or a skipped/neutral required check, is not enough.
    """
    if total is not None and total != len(check_runs):
        raise GuardError("could not read every check run of the commit")
    issued = [run for run in check_runs if run.get("name") == required
              and (run.get("app") or {}).get("slug") == app]
    if not issued:
        raise GuardError(f"required check '{required}' from '{app}' did not run")
    for run in issued:
        if run.get("status") != "completed" or run.get("conclusion") != "success":
            raise GuardError(
                f"required check '{required}' is {run.get('status')}/{run.get('conclusion')}, not success"
            )
    return f"{required} ({app})"


def ci_passed(repo: Repo, sha: str, required: str) -> str:
    """Latest CI result on a commit: the required check must be success."""
    data = repo.api(f"commits/{sha}/check-runs?per_page=100&filter=latest")
    try:
        return verify_checks(data.get("check_runs", []), required, total=data.get("total_count"))
    except GuardError as error:
        raise GuardError(f"CI on {sha[:12]}: {error}") from None


def last_production_sha(repo: Repo) -> str | None:
    """The commit of the newest production deployment that succeeded, if any."""
    for page in range(1, MAX_DEPLOYMENT_PAGES + 1):
        deployments = repo.api(f"deployments?environment=production&per_page=100&page={page}")
        for deployment in deployments:
            statuses = repo.api(f"deployments/{deployment['id']}/statuses?per_page=100")
            if any(status.get("state") == "success" for status in statuses):
                sha = str(deployment.get("sha", ""))
                if SHA.match(sha):
                    return sha
        if len(deployments) < 100:
            return None
    raise GuardError("too many production deployments without a success; cannot tell the production version")


def pull_record(pull: Mapping[str, Any], passed: str, checks: list[dict], source: str) -> dict:
    return {
        "number": int(pull["number"]),
        "merge_sha": str(pull.get("merge_commit_sha", "")),
        "head_sha": str((pull.get("head") or {}).get("sha", "")),
        "ci": passed,
        "issues": referenced_issues(f"{pull.get('title', '')}\n{pull.get('body') or ''}"),
        "checks": checks,
        "source": source,
    }


def resolve_base(repo: Repo, sha: str) -> str | None:
    """The production version this release is compared with.

    None means nothing was ever released: then every app/ change in the whole
    history of the candidate counts. The base is never typed in by a person,
    so earlier changes cannot be left out by choosing a later base.
    """
    base = last_production_sha(repo)
    if base is None:
        return None
    if base == sha:
        raise Skip("the candidate is already the production version")
    if not repo.is_ancestor(base, sha):
        raise GuardError(f"production version {base[:12]} is not part of the candidate {sha[:12]}")
    return base


def api_base(repo: Repo, base: str | None) -> str | None:
    """Where the runtime's unreleased history starts: the production version, when it shipped the API.

    A production version without the declaration released no runtime, however
    far it moved along main. The first release of an app that declares the API
    therefore vets the whole history of gov_api/ (each commit in a merged pull
    request with green CI), not only what changed after an unrelated static release.
    """
    return base if base is not None and repo.declared_api_at(base) else None


def collect_pulls(repo: Repo, base: str | None, sha: str, api: bool = False) -> tuple[dict[int, dict], set[int]]:
    """Every merged pull request that changed app/ between production and the candidate.

    With `api` (the candidate's app declares the government API) the shared
    runtime is part of what is shipped: pull requests that changed gov_api/ are
    collected too, so a fix of the Worker or a migration is released without an
    app change. Returns (pull requests, numbers of those that changed only the
    runtime: they are verified by the API proof on dev, not by page text).
    """
    commits = repo.app_commits(base, sha)
    runtime = [commit for commit in (repo.api_commits(api_base(repo, base), sha) if api else [])
               if commit not in commits]
    if len(commits) + len(runtime) > MAX_APP_COMMITS:
        raise GuardError(f"more than {MAX_APP_COMMITS} app commits since production; release in smaller steps")
    if not commits and not runtime:
        raise Skip("the candidate has no app change since the production version"
                   + (" and no change of the government API runtime" if api else ""))
    pulls: dict[int, dict] = {}
    page: set[int] = set()
    direct = []
    for commit in commits + runtime:
        owners = [pull for pull in repo.api(f"commits/{commit}/pulls") if is_merged_into_main(pull, repo.name)]
        if not owners:
            direct.append(commit[:12])
        pulls.update((int(pull["number"]), pull) for pull in owners)
        if commit in commits:
            page.update(int(pull["number"]) for pull in owners)
    if direct:
        raise GuardError("the candidate contains unverified app changes that belong to no merged pull request: "
                         + ", ".join(direct))
    if len(pulls) > MAX_PRS:
        raise GuardError(f"more than {MAX_PRS} pull requests in one release")
    return dict(sorted(pulls.items())), set(pulls) - page


def requested_route(repo: Repo, pull: Mapping[str, Any]) -> Route:
    """What an issue this pull request closes asked of the government API (falsy: it did not select it).

    The same trust as an acceptance line: the issue was written by a member of
    the repository before the pull request existed. Only the fixed markers of
    the intake count; a malformed one blocks instead of being guessed.
    """
    for number in referenced_issues(f"{pull.get('title', '')}\n{pull.get('body') or ''}", CLOSING_REF)[:MAX_ISSUES_PER_PR]:
        try:
            issue = repo.api(f"issues/{number}")
        except GuardError:
            continue
        created, opened = str(issue.get("created_at") or ""), str(pull.get("created_at") or "")
        if ("pull_request" in issue or issue.get("author_association") not in TRUSTED_ASSOCIATIONS
                or not created or not opened or created >= opened):
            continue
        try:
            route = read_route(issue.get("body"))
        except ContractError:
            raise GuardError(f"issue #{number} has a capability marker that is not in the fixed form") from None
        if route:
            return route
    return Route()


def check_release_candidate(repo: Repo, sha: str, required: str, checks_dir: Path,
                            app_dir: Path | None = None) -> dict:
    """Everything that can be known before touching dev.

    Raises Skip when there is nothing to do for this commit and GuardError on
    any gap. The pull requests are found here, never typed in. With `app_dir`
    (the candidate's app/), a pull request whose issue selected the government
    API is only released with an app that declares it.
    """
    if not SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    head = str((repo.api("branches/main").get("commit") or {}).get("sha", ""))
    if head != sha:
        raise Skip(f"superseded: main is now at {head[:12]}, which gets its own run")
    base = resolve_base(repo, sha)
    try:
        ci_passed(repo, sha, required)
    except GuardError as error:
        raise Skip(f"not released until CI has succeeded on main: {error}") from None

    records, problems = [], []
    declaration = site_declares_api(app_dir) if app_dir is not None else None
    declared = declaration is not None
    asked: tuple[int, tuple[str, ...]] | None = None  # the newest request that names procedures decides
    pulls, runtime_only = collect_pulls(repo, base, sha, declared)
    for number, pull in pulls.items():
        try:
            merge_sha = str(pull["merge_commit_sha"])
            if not repo.is_ancestor(merge_sha, sha):
                raise GuardError(f"is not contained in the candidate {sha[:12]}")
            floor = api_base(repo, base) if number in runtime_only else base
            if floor is not None and repo.is_ancestor(merge_sha, floor):
                raise GuardError(f"is already in the production version {floor[:12]}")
            passed = ci_passed(repo, str((pull.get("head") or {}).get("sha", "")), required)
            if number in runtime_only:
                records.append(pull_record(pull, passed, [dict(API_CHECK)], "the government API proof on dev"))
                continue
            route = requested_route(repo, pull) if app_dir is not None else Route()
            if route and not declared:
                raise GuardError(f"its issue selected the government API ({API_CAPABILITY}) but the app has no "
                                 f"{SERVICE_FILE}: a static page cannot stand in for the API")
            if route and route.procedures:
                asked = (number, route.procedures)
            records.append(pull_record(pull, passed, *resolve_checks(repo, checks_dir, pull)))
        except GuardError as error:
            problems.append(f"#{number}: {error}")
    if asked and declaration is not None and set(declaration["procedures"]) != set(asked[1]):
        problems.append(f"#{asked[0]}: its issue asks the government API for {', '.join(asked[1])}, but the app "
                        f"declares {', '.join(declaration['procedures'])}")
    if problems:
        raise GuardError("release blocked:\n  " + "\n  ".join(problems))
    # Runtime-only pull requests show no page text: all of them are verified by the one API proof.
    own = {record["number"]: record["checks"] for record in records if record["number"] not in runtime_only}
    try:
        check_own_checks(own)
    except GuardError:
        # Only now are repair links read: a release that passes without them never depends on them.
        repairs = {number: repair_targets(repo, pull) for number, pull in pulls.items() if number in own}
        if not any(repairs.values()):
            raise
        check_own_checks(own, repairs)
    return {"sha": sha, "base": base or "", "prs": records}


# ------------------------------------------------- what each PR must show


def load_checks(checks_dir: Path, number: int, resolved: bool = False) -> list[dict]:
    """Read <checks_dir>/<number>.json: what the PR must show on the dev site.

    Only a path, an expected status and expected texts can be declared. There
    is no way to declare a command. `resolved`: the file was written by this
    release for the candidate (write_checks); only there may the one fixed API
    check appear, which the release assigns to runtime-only pull requests.
    """
    path = checks_dir / f"{number}.json"
    where = f"{CHECKS_DIR}/{number}.json"
    if path.is_symlink() or not path.is_file():
        raise GuardError(f"no behaviour check is declared ({where} is missing)")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise GuardError(f"{where} is not valid JSON") from None
    if not isinstance(data, dict) or set(data) != {"pr", "checks"}:
        raise GuardError(f"{where} must have exactly the keys 'pr' and 'checks'")
    if type(data["pr"]) is not int or data["pr"] != number:
        raise GuardError(f"{where}: 'pr' must be {number}")
    checks = data["checks"]
    if not isinstance(checks, list) or not checks:
        raise GuardError(f"{where}: 'checks' must list at least one check")
    if len(checks) > MAX_CHECKS_PER_PR:
        raise GuardError(f"{where}: more than {MAX_CHECKS_PER_PR} checks")
    return [dict(API_CHECK) if resolved and item == API_CHECK else _valid_check(item, f"{where} check {index}")
            for index, item in enumerate(checks, 1)]


def _valid_check(item: object, where: str) -> dict:
    if not isinstance(item, dict) or not {"name", "path", "contains"} <= set(item) <= {
        "name", "path", "status", "contains"
    }:
        raise GuardError(f"{where}: allowed keys are name, path, contains and optional status")
    name, path, contains = item["name"], item["path"], item["contains"]
    status = item.get("status", 200)
    if not isinstance(name, str) or not name.strip() or len(name) > 120 or not name.isprintable():
        raise GuardError(f"{where}: 'name' must be a short one-line text")
    if (not isinstance(path, str) or not CHECK_PATH.match(path) or len(path) > 200
            or "//" in path or ".." in path or path == "/" + VERSION_FILE):
        raise GuardError(f"{where}: 'path' must be a plain site path such as /index.html")
    if type(status) is not int or not (200 <= status <= 599) or 300 <= status < 400:
        raise GuardError(f"{where}: 'status' must be an HTTP status that is not a redirect")
    if (not isinstance(contains, list) or not 1 <= len(contains) <= 10
            or not all(isinstance(text, str) and text.strip() and len(text) <= 300 for text in contains)):
        raise GuardError(f"{where}: 'contains' must list 1 to 10 expected texts")
    return {"name": name, "path": path, "status": status, "contains": list(contains)}


# The check of a pull request that changed only the shared API runtime. It is not a page request: it passes
# exactly when the API of this commit was deployed to dev and proven there (migrations, /health, smoke client).
API_CHECK = {"name": "government API: migrations, commit-bound health and smoke client on dev", "api": "smoke"}


def issue_checks(issue: Mapping[str, Any], pull: Mapping[str, Any]) -> list[dict]:
    """Checks taken from the acceptance lines of the issue a pull request closes.

    The expectation comes from the request, written before the pull request
    existed, by a member of the repository. It is never read from the app.
    """
    if "pull_request" in issue:
        raise GuardError("is a pull request, not an issue")
    if issue.get("author_association") not in TRUSTED_ASSOCIATIONS:
        raise GuardError("was not written by a member of this repository")
    created, opened = str(issue.get("created_at") or ""), str(pull.get("created_at") or "")
    if not created or not opened or created >= opened:
        raise GuardError("was not written before the pull request")
    body = (issue.get("body") or "").replace("\r\n", "\n").replace("\r", "\n")  # GitHub may store CRLF
    parts = ACCEPTANCE_HEADING.split(body, maxsplit=1)
    section = re.split(r"(?m)^#{1,2}\s", parts[1])[0] if len(parts) == 2 else ""
    texts: list[str] = []
    for line in section.splitlines():
        match = ACCEPTANCE_LINE.match(line)
        if match and match.group(1).strip() and match.group(1) not in texts:
            texts.append(match.group(1))
    if not texts:
        raise GuardError("has no verifiable acceptance line under '## 完了条件' "
                         "(expected: トップページのHTMLに「...」がそのまま書かれ、画面に表示される)")
    if len(texts) > MAX_CHECKS_PER_PR:  # never drop a condition: all of them or none
        raise GuardError(f"has more than {MAX_CHECKS_PER_PR} acceptance lines")
    return [_valid_check({"name": f"完了条件「{text}」"[:120], "path": "/", "contains": [text]},
                         f"issue #{issue.get('number')}") for text in texts]


def resolve_checks(repo: Repo, checks_dir: Path, pull: Mapping[str, Any]) -> tuple[list[dict], str]:
    """(checks, where they come from) for one pull request, or GuardError.

    A declaration file in the candidate wins. Otherwise every issue the pull
    request closes must supply acceptance lines. There is no fallback such as
    "the page answers 200".
    """
    number = int(pull["number"])
    path = checks_dir / f"{number}.json"
    if path.is_symlink() or path.exists():
        return load_checks(checks_dir, number), f"{CHECKS_DIR}/{number}.json"
    issues = referenced_issues(f"{pull.get('title', '')}\n{pull.get('body') or ''}", CLOSING_REF)
    if not issues:
        raise GuardError(f"no behaviour check: it closes no issue and {CHECKS_DIR}/{number}.json is missing")
    if len(issues) > MAX_ISSUES_PER_PR:
        raise GuardError(f"closes more than {MAX_ISSUES_PER_PR} issues")
    checks: list[dict] = []
    for issue_number in issues:
        try:
            found = issue_checks(repo.api(f"issues/{issue_number}"), pull)
        except GuardError as error:
            raise GuardError(f"no behaviour check: issue #{issue_number} {error}") from None
        checks += [check for check in found if check not in checks]
    if len(checks) > MAX_CHECKS_PER_PR:
        raise GuardError(f"no behaviour check: its issues have more than {MAX_CHECKS_PER_PR} acceptance lines "
                         "together; none is dropped")
    return checks, "issue " + ", ".join(f"#{n}" for n in issues)


def repair_targets(repo: Repo, pull: Mapping[str, Any]) -> list[int]:
    """The pull requests whose behaviour this one restores, or [].

    A repair closes exactly one incident issue (resilience/): line 1 is the
    incident marker, line 2 names the pull requests. The statement is trusted
    like an acceptance line: written by a member of the repository, before the
    pull request existed. Anything else is not a repair.
    """
    issues = referenced_issues(f"{pull.get('title', '')}\n{pull.get('body') or ''}", CLOSING_REF)
    if len(issues) != 1:
        return []
    try:
        issue = repo.api(f"issues/{issues[0]}")
    except GuardError:
        return []
    created, opened = str(issue.get("created_at") or ""), str(pull.get("created_at") or "")
    if ("pull_request" in issue or issue.get("author_association") not in TRUSTED_ASSOCIATIONS
            or not created or not opened or created >= opened):
        return []
    lines = (issue.get("body") or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    match = REPAIR_LINE.match(lines[1].strip()) if len(lines) > 1 and INCIDENT_LINE.match(lines[0].strip()) else None
    return sorted({int(number) for number in match.group(1).split(",")}) if match else []


def check_own_checks(declared: Mapping[int, list[dict]], repairs: Mapping[int, list[int]] | None = None) -> None:
    """Pull requests may share assertions, but each needs at least one of its own.

    A PR whose every check is also required of another PR of the release has
    not been verified on its own behaviour.

    A repair (`repairs`: number -> the pull requests it restores) has no
    behaviour of its own to show: it is verified against what those pull
    requests must show. It is left out of this comparison only if every one of
    them is in this release, was opened before it, and the repair is checked
    for nothing they are not checked for. Its checks still run on dev.
    """
    keys = {number: {(check["path"], check["status"], tuple(sorted(check["contains"]))) for check in checks}
            for number, checks in declared.items()}
    linked = {
        number for number, targets in (repairs or {}).items()
        if number in keys and targets and all(target in keys and target < number for target in targets)
        and keys[number] <= set().union(*(keys[target] for target in targets))
    }
    for number, own in keys.items():
        if number in linked:
            continue
        others = set().union(*(other for n, other in keys.items() if n != number and n not in linked))
        if not own - others:
            raise GuardError(
                f"#{number} has no check of its own (every check is shared with another pull request)"
            )


def write_checks(dest: Path, records: list[dict]) -> None:
    """Save the resolved checks in the declaration format, one file per pull request."""
    dest.mkdir(parents=True, exist_ok=True)
    for record in records:
        (dest / f"{record['number']}.json").write_text(
            json.dumps({"pr": record["number"], "checks": record["checks"]}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")


# ------------------------------------------------------------------ staging


def check_static_tree(src: Path) -> list[str]:
    """Return the relative files of a static-only tree, or raise GuardError."""
    if src.is_symlink() or not src.is_dir():
        raise GuardError(f"{src} must be a real directory")
    if not (src / "index.html").is_file():
        raise GuardError(f"{src}/index.html is required")
    files, problems = [], []
    for root, dirs, names in os.walk(src, followlinks=False):
        root_path = Path(root)
        for name in sorted(dirs + names):
            path = root_path / name
            rel = path.relative_to(src).as_posix()
            if path.is_symlink():
                problems.append(f"{rel}: symlinks are not allowed")
            elif name.startswith("."):
                problems.append(f"{rel}: dotfiles are not deployed")
            elif name.lower() in FORBIDDEN_NAMES:
                problems.append(f"{rel}: Pages control file or reserved name, static assets only")
            elif path.is_dir():
                continue
            elif not path.is_file():
                problems.append(f"{rel}: not a regular file")
            elif path.suffix.lower() not in ALLOWED_EXTENSIONS:
                problems.append(f"{rel}: file type is not on the static allowlist")
            elif path.stat().st_size > MAX_FILE_BYTES:
                problems.append(f"{rel}: larger than {MAX_FILE_BYTES} bytes")
            else:
                files.append(rel)
        dirs[:] = [d for d in dirs if not (root_path / d).is_symlink()
                   and not d.startswith(".") and d.lower() not in FORBIDDEN_NAMES]
    if len(files) > MAX_FILES:
        problems.append(f"more than {MAX_FILES} files")
    if SERVICE_FILE in files:
        try:
            parse_service((src / SERVICE_FILE).read_bytes())
        except (ContractError, OSError) as error:
            problems.append(f"{SERVICE_FILE}: not a valid API declaration ({error})")
    if problems:
        raise GuardError("app is not deployable:\n  " + "\n  ".join(sorted(problems)))
    return sorted(files)


def tree_digest(site: Path) -> str:
    """sha256 over every file name and content of a staged site."""
    if site.is_symlink() or not site.is_dir():
        raise GuardError(f"{site} must be a real directory")
    digest = hashlib.sha256()
    for path in sorted(site.rglob("*"), key=lambda p: p.relative_to(site).as_posix()):
        if path.is_symlink():
            raise GuardError("the staged site must not contain symlinks")
        if path.is_file():
            rel = path.relative_to(site).as_posix().encode("utf-8")
            digest.update(len(rel).to_bytes(4, "big") + rel)
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def check_factory_tree(src: Path) -> list[str]:
    """Return deployable files under gov/demo, or raise GuardError."""
    if src.is_symlink() or not src.is_dir():
        raise GuardError(f"{src} must be a real directory")
    if not (src / "dashboard.html").is_file():
        raise GuardError(f"{src}/dashboard.html is required")
    if not (src / "index.html").is_file():
        raise GuardError(f"{src}/index.html is required")
    files, problems = [], []
    for root, dirs, names in os.walk(src, followlinks=False):
        root_path = Path(root)
        for name in sorted(dirs + names):
            path = root_path / name
            rel = path.relative_to(src).as_posix()
            if _DEV_SHARE_SEGMENT in rel.split("/"):
                problems.append(f"{rel}: must not be published")
            elif path.is_symlink():
                problems.append(f"{rel}: symlinks are not allowed")
            elif name.startswith("."):
                problems.append(f"{rel}: dotfiles are not deployed")
            elif name.lower() in FORBIDDEN_NAMES:
                problems.append(f"{rel}: Pages control file or reserved name, static assets only")
            elif path.is_dir():
                continue
            elif not path.is_file():
                problems.append(f"{rel}: not a regular file")
            elif path.suffix.lower() not in FACTORY_ALLOWED_EXTENSIONS:
                continue
            elif path.stat().st_size > MAX_FILE_BYTES:
                problems.append(f"{rel}: larger than {MAX_FILE_BYTES} bytes")
            else:
                files.append(rel)
        dirs[:] = [
            d for d in dirs
            if not (root_path / d).is_symlink()
            and not d.startswith(".")
            and d.lower() not in FORBIDDEN_NAMES
            and _DEV_SHARE_SEGMENT not in (root_path / d).relative_to(src).as_posix().split("/")
        ]
    if len(files) > MAX_FILES:
        problems.append(f"more than {MAX_FILES} files")
    if problems:
        raise GuardError("factory demo is not deployable:\n  " + "\n  ".join(sorted(problems)))
    return sorted(files)


def stage_factory(src: Path, dest: Path, sha: str) -> str:
    """Copy gov/demo static assets to dest and return the site digest."""
    if not SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    files = check_factory_tree(src)
    if dest.exists() and any(dest.iterdir()):
        raise GuardError(f"{dest} must be empty")
    for rel in files:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / rel, target, follow_symlinks=False)
    (dest / VERSION_FILE).write_text(json.dumps({"sha": sha}) + "\n", encoding="utf-8")
    validate_factory_artifact(dest)
    return tree_digest(dest)


def factory_project_name(env: Mapping[str, str]) -> str:
    project = (env.get("FACTORY_DEMO_PAGES_PROJECT") or "").strip() or DEFAULT_FACTORY_PROJECT
    if not PROJECT_NAME.match(project):
        raise GuardError("FACTORY_DEMO_PAGES_PROJECT must be a Pages project name (a-z, 0-9, -)")
    return project


def factory_site_url(env: Mapping[str, str]) -> str:
    url = (env.get("FACTORY_DEMO_URL") or "").strip() or DEFAULT_FACTORY_URL
    validate_site_url(url)
    return url


def missing_factory_deploy_vars(env: Mapping[str, str]) -> list[str]:
    return [var for var in FACTORY_REQUIRED_VARS if not env.get(var, "").strip()]


def load_factory_target(env: Mapping[str, str]) -> Target:
    """Validate factory Pages settings (public site; Access not used)."""
    missing = missing_factory_deploy_vars(env)
    if missing:
        raise GuardError("repository variables not set: " + ", ".join(missing))
    if not ACCOUNT_ID.match(env.get("CLOUDFLARE_ACCOUNT_ID", "")):
        raise GuardError("CLOUDFLARE_ACCOUNT_ID must be the 32-character hex account id")
    return Target("factory", factory_project_name(env), factory_site_url(env))


def validate_factory_artifact(site: Path) -> None:
    """Ensure the staged factory site has no dev tooling or obvious secrets."""
    forbidden_text = ("BEGIN PRIVATE KEY", "CLOUDFLARE_API_TOKEN", "CF_ACCESS_CLIENT_SECRET")
    for path in sorted(site.rglob("*"), key=lambda p: p.relative_to(site).as_posix()):
        if path.is_symlink():
            raise GuardError("the staged factory site must not contain symlinks")
        if not path.is_file():
            continue
        rel = path.relative_to(site).as_posix()
        if _DEV_SHARE_SEGMENT in rel.split("/"):
            raise GuardError(f"staged factory site must not include {_DEV_SHARE_SEGMENT}: {rel}")
        if path.suffix.lower() == ".py":
            raise GuardError(f"staged factory site must not include Python sources: {rel}")
        if path.name.startswith("."):
            raise GuardError(f"staged factory site has a forbidden file: {rel}")
        if path.name.lower() in FORBIDDEN_NAMES and path.name != VERSION_FILE:
            raise GuardError(f"staged factory site has a forbidden file: {rel}")
        if path.suffix.lower() not in FACTORY_ALLOWED_EXTENSIONS and path.name != VERSION_FILE:
            continue
        if path.stat().st_size > MAX_BODY_BYTES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for needle in forbidden_text:
            if needle in text:
                raise GuardError(f"staged factory site must not contain {needle!r} ({rel})")


def factory_plan(env: Mapping[str, str], event: str, demo_dir: Path) -> tuple[str, list[str]]:
    """Return (mode, reasons) for the gov/demo Pages release."""
    if event not in (*AUTOMATIC_EVENTS, "workflow_dispatch"):
        raise GuardError(f"unsupported event: {event}")
    if event == "workflow_run" and (problem := trigger_problem(env)):
        return "skipped", [problem]
    reasons = []
    if not (demo_dir / "index.html").is_file():
        reasons.append(f"{demo_dir}/index.html does not exist yet")
    if not (demo_dir / "dashboard.html").is_file():
        reasons.append(f"{demo_dir}/dashboard.html does not exist yet")
    missing = missing_factory_deploy_vars(env)
    if missing:
        reasons.append("repository variables not set: " + ", ".join(missing))
    if reasons:
        if event in AUTOMATIC_EVENTS:
            return "waiting", reasons
        raise GuardError("a factory release was requested but is not possible yet: " + "; ".join(reasons))
    load_factory_target(env)
    return "release", []


def stage(src: Path, dest: Path, sha: str) -> str:
    """Copy app/ to dest, add the version file, return the site digest."""
    if not SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    files = check_static_tree(src)
    if dest.exists() and any(dest.iterdir()):
        raise GuardError(f"{dest} must be empty")
    for rel in files:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / rel, target, follow_symlinks=False)
    (dest / VERSION_FILE).write_text(json.dumps({"sha": sha}) + "\n", encoding="utf-8")
    return tree_digest(dest)


def verify_site(site: Path, sha: str, digest: str) -> None:
    """The directory about to be uploaded is exactly the one staged for sha."""
    if tree_digest(site) != digest:
        raise GuardError("the site to deploy is not the staged artifact (digest mismatch)")
    try:
        staged = json.loads((site / VERSION_FILE).read_text(encoding="utf-8")).get("sha")
    except (OSError, ValueError, AttributeError):
        staged = None
    if staged != sha:
        raise GuardError("the staged artifact was built for a different commit")


# ------------------------------------------------------------------ probing


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # never follow
        return None


def http_get(url: str, headers: Mapping[str, str] | None = None,
             timeout: float = 15.0) -> tuple[int, str, bytes]:
    """GET without following redirects. Returns (status, location, body)."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.headers.get("Location", ""), response.read(MAX_BODY_BYTES)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.headers.get("Location", ""), error.read(MAX_BODY_BYTES)


def classify(status: int, location: str, team_domain: str) -> str:
    """'protected' only when the response is a redirect to the team's Access login."""
    if 200 <= status < 300:
        return "public"
    if status in (301, 302, 303, 307, 308):
        target = urllib.parse.urlsplit(location)
        if target.scheme == "https" and target.hostname == team_domain.lower():
            return "protected"
    return "unknown"


def probe_protected(url: str, team_domain: str, attempts: int = 1, delay: float = 5.0,
                    fetch: Fetch = http_get, sleep: Sleep = time.sleep) -> str:
    """Return 'protected', or raise. A public answer fails at once."""
    validate_site_url(url)
    detail = "no attempt made"
    for attempt in range(attempts):
        if attempt:
            sleep(delay)
        try:
            status, location, _ = fetch(url)
        except (urllib.error.URLError, OSError) as error:
            detail = f"request failed: {type(error).__name__}"
            continue
        result = classify(status, location, team_domain)
        if result == "protected":
            return result
        if result == "public":
            raise GuardError(
                f"{url} answered HTTP {status} without login. It is NOT behind "
                "Cloudflare Access. Fix the Access application before deploying."
            )
        detail = f"HTTP {status}, not a redirect to {team_domain}"
    raise GuardError(f"could not confirm Cloudflare Access on {url}: {detail}")


def probe_public_http(url: str, path: str, team_domain: str = "", attempts: int = 6, delay: float = 10.0,
                      expected: int = 200, fetch: Fetch = http_get, sleep: Sleep = time.sleep) -> None:
    """Require a plain HTTP success without a Cloudflare Access login redirect."""
    if not CHECK_PATH.match(path):
        raise GuardError(f"refusing to request {path!r}")
    host = site_host(url)
    full = f"https://{host}{path}"
    team = team_domain.lower().strip()
    detail = "no attempt made"
    for attempt in range(attempts):
        if attempt:
            sleep(delay)
        try:
            status, location, _ = fetch(full)
        except (urllib.error.URLError, OSError) as error:
            detail = f"request failed: {type(error).__name__}"
            continue
        if team and status in (301, 302, 303, 307, 308):
            target = urllib.parse.urlsplit(location)
            if target.hostname and target.hostname.lower() == team:
                raise GuardError(f"{full} redirects to Cloudflare Access; the factory site must stay public")
        if status == expected:
            return
        detail = f"HTTP {status}"
    raise GuardError(f"{full} must answer HTTP {expected} without login (last: {detail})")


@dataclass(frozen=True)
class AccessToken:
    """An Access service token of one environment."""

    client_id: str
    client_secret: str

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "AccessToken | None":
        client_id, secret = env.get("CF_ACCESS_CLIENT_ID", ""), env.get("CF_ACCESS_CLIENT_SECRET", "")
        return cls(client_id, secret) if client_id and secret else None


def site_get(target: Target, path: str, token: AccessToken, fetch: Fetch = http_get) -> tuple[int, str, bytes]:
    """The only place that sends a service token: https://<the target's own host><path>.

    Redirects are never followed, so the token is not forwarded anywhere.
    """
    if not CHECK_PATH.match(path) or "//" in path or ".." in path:
        raise GuardError(f"refusing to request {path!r}")
    headers = {"CF-Access-Client-Id": token.client_id, "CF-Access-Client-Secret": token.client_secret}
    return fetch(f"https://{target.host}{path}", headers)


def served_sha(target: Target, token: AccessToken, fetch: Fetch = http_get) -> tuple[str | None, str]:
    """Return (sha served by the site, detail)."""
    try:
        status, _, body = site_get(target, "/" + VERSION_FILE, token, fetch)
    except (urllib.error.URLError, OSError) as error:
        return None, f"request failed: {type(error).__name__}"
    if status != 200:
        return None, f"HTTP {status} (is the service token allowed by an Access policy?)"
    try:
        sha = json.loads(body.decode("utf-8")).get("sha")
    except (ValueError, AttributeError):
        return None, f"{VERSION_FILE} is not the expected JSON"
    if not isinstance(sha, str):
        return None, f"{VERSION_FILE} is not the expected JSON"
    return sha, f"serves {sha}"


def probe_content(target: Target, sha: str, token: AccessToken, attempts: int = 6, delay: float = 10.0,
                  fetch: Fetch = http_get, sleep: Sleep = time.sleep) -> None:
    """Confirm that the site serves this commit."""
    detail = "no attempt made"
    for attempt in range(attempts):
        if attempt:
            sleep(delay)
        served, detail = served_sha(target, token, fetch)
        if served == sha:
            return
    raise GuardError(f"{target.name} does not serve {sha[:12]}: {detail}")


def deployment_url(log_text: str, site_url: str) -> str:
    """Pick the per-deployment *.pages.dev URL out of wrangler's output."""
    production = site_host(site_url)
    urls: list[str] = []
    for url in PAGES_URL.findall(log_text):
        host = urllib.parse.urlsplit(url).hostname
        if host is None or host == production or url in urls:
            continue
        # On *.pages.dev only this project's own deployments are accepted.
        if production.endswith(".pages.dev") and not host.endswith("." + production):
            continue
        urls.append(url)
    if len(urls) != 1:
        raise GuardError(
            f"expected exactly one deployment URL of this project in the wrangler output, found {len(urls)}"
        )
    return urls[0]


# ---------------------------------------------------------------- deploying


def run_wrangler(target: Target, site: Path, sha: str, env: Mapping[str, str]) -> str:
    """Upload the staged site to the named, existing Pages project."""
    child = {k: v for k, v in env.items() if not k.startswith("CF_ACCESS_")}
    child.update(WRANGLER_SEND_METRICS="false", CI="true")
    # An empty working directory: nothing but the staged site (no functions/,
    # no wrangler config, no git data) can be picked up.
    with tempfile.TemporaryDirectory() as empty:
        proc = subprocess.run(
            ["npx", "--yes", WRANGLER, "pages", "deploy", str(site.resolve()),
             "--project-name", target.project, "--branch", "main", "--commit-hash", sha,
             "--commit-message", f"{target.name} {sha}", "--commit-dirty=true"],
            cwd=empty, env=child, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
    print(proc.stdout)
    if proc.returncode != 0:
        raise GuardError(f"wrangler failed for {target.name} (exit {proc.returncode})")
    return proc.stdout


Wrangler = Callable[[Target, Path, str, Mapping[str, str]], str]


def ensure_pages_project(project: str, env: Mapping[str, str]) -> None:
    """Create the Pages project if it is missing (idempotent)."""
    if not PROJECT_NAME.match(project):
        raise GuardError("project name is invalid")
    child = {k: v for k, v in env.items() if not k.startswith("CF_ACCESS_")}
    child.update(WRANGLER_SEND_METRICS="false", CI="true")
    if not child.get("CLOUDFLARE_API_TOKEN"):
        raise GuardError("secret CLOUDFLARE_API_TOKEN is not set")
    with tempfile.TemporaryDirectory() as empty:
        proc = subprocess.run(
            ["npx", "--yes", WRANGLER, "pages", "project", "create", project, "--production-branch", "main"],
            cwd=empty, env=child, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
    print(proc.stdout)
    if proc.returncode == 0:
        return
    lowered = proc.stdout.lower()
    if "already exists" in lowered or "already been taken" in lowered or "8000007" in proc.stdout:
        return
    raise GuardError(f"wrangler pages project create failed (exit {proc.returncode})")


def deploy_factory_site(env: Mapping[str, str], site: Path, sha: str, digest: str,
                        wrangler: Wrangler = run_wrangler, fetch: Fetch = http_get,
                        sleep: Sleep = time.sleep) -> dict[str, str]:
    """Deploy the staged gov/demo site to the factory Pages project."""
    if not SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    target = load_factory_target(env)
    team = (env.get("CF_ACCESS_TEAM_DOMAIN") or "").strip()
    verify_site(site, sha, digest)
    validate_factory_artifact(site)
    if not env.get("CLOUDFLARE_API_TOKEN"):
        raise GuardError("secret CLOUDFLARE_API_TOKEN is not set")
    ensure_pages_project(target.project, env)
    log = wrangler(target, site, sha, env)
    unique = deployment_url(log, target.url)
    for check_url in (target.url, unique):
        probe_public_http(check_url, "/", team_domain=team, fetch=fetch, sleep=sleep)
        probe_public_http(check_url, "/dashboard.html", team_domain=team, fetch=fetch, sleep=sleep)
    return {"environment": "factory", "project": target.project, "url": target.url,
            "deployment_url": unique, "sha": sha, "digest": digest, "content": "public"}


def deploy_site(env: Mapping[str, str], name: str, site: Path, sha: str, digest: str,
                verdict: Mapping[str, Any] | None = None, prs: list[int] | None = None,
                require_content: bool = False, wrangler: Wrangler = run_wrangler,
                fetch: Fetch = http_get, sleep: Sleep = time.sleep,
                api_result: Mapping[str, Any] | None = None) -> dict:
    """Deploy one environment. Production needs the verdict of the dev verification.

    A site that declares the government API is only uploaded after the API of
    the same commit was deployed and proven in this environment (`api_result`).
    """
    if name not in ENV_PREFIX:
        raise GuardError(f"unknown environment: {name}")
    if not SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    names: tuple[str, ...] = (DEV, PRODUCTION) if name == PRODUCTION else (DEV,)
    targets = load_config(env, names)
    target = targets[name]
    team = env["CF_ACCESS_TEAM_DOMAIN"]
    api_digest = ""
    if site_declares_api(site) is not None:  # the site itself says so; its bytes are checked against the digest below
        api_digest = check_api_result(api_result, name, sha, digest)
    if name == PRODUCTION:
        authorize_production(verdict, sha, prs or [], digest, targets[DEV], api_digest)
    verify_site(site, sha, digest)
    token = AccessToken.from_env(env)
    if require_content and token is None:
        raise GuardError(f"the Access service token of {name} is required (CF_ACCESS_CLIENT_ID / _SECRET)")
    if not env.get("CLOUDFLARE_API_TOKEN"):
        raise GuardError(f"secret CLOUDFLARE_API_TOKEN is not set on the {name} environment")
    probe_protected(target.url, team, attempts=3, fetch=fetch, sleep=sleep)

    log = wrangler(target, site, sha, env)

    unique = deployment_url(log, target.url)
    probe_protected(target.url, team, attempts=6, delay=10, fetch=fetch, sleep=sleep)
    probe_protected(unique, team, attempts=6, delay=10, fetch=fetch, sleep=sleep)
    content = "unverified"
    if token is not None:
        probe_content(target, sha, token, fetch=fetch, sleep=sleep)
        content = "verified"
    return {"environment": name, "project": target.project, "url": target.url,
            "deployment_url": unique, "sha": sha, "digest": digest, "content": content}


# ------------------------------------------------------- the government API


@dataclass(frozen=True)
class ApiTarget:
    """The Worker and the D1 database of one environment."""

    name: str
    worker: str
    url: str
    database_id: str

    @property
    def host(self) -> str:
        return site_host(self.url)


def site_declares_api(site: Path) -> dict | None:
    """The declaration inside an app/ or a staged site: None for a plain static site."""
    path = site / SERVICE_FILE
    if path.is_symlink():
        raise GuardError(f"{SERVICE_FILE} must be a regular file")
    if not path.exists():
        return None
    try:
        return parse_service(path.read_bytes())
    except (ContractError, OSError) as error:
        raise GuardError(f"{SERVICE_FILE} is not a valid API declaration: {error}") from None


def api_runtime_files(src: Path) -> list[str]:
    """The files of the shared runtime that are shipped, or GuardError.

    Only code, data and migrations: tests, documents, local tooling and any
    wrangler configuration stay behind (the configuration is written by this
    release, from the settings of the environment).
    """
    if src.is_symlink() or not src.is_dir():
        raise GuardError(f"the app declares the government API, but the shared runtime {src.name}/ is not part of "
                         "this commit; nothing is deployed until it is")
    files, problems = [], []
    for root, dirs, names in os.walk(src, followlinks=False):
        root_path = Path(root)
        for name in sorted(names):
            path = root_path / name
            rel = path.relative_to(src).as_posix()
            if name.startswith(".") or path.suffix.lower() not in API_EXTENSIONS or API_SKIPPED_FILES.match(name):
                continue
            if rel in (SERVICE_FILE, API_VERSION_FILE):
                continue  # written by the release itself
            if path.is_symlink() or not path.is_file():
                problems.append(f"{rel}: not a regular file")
            elif path.stat().st_size > MAX_FILE_BYTES:
                problems.append(f"{rel}: larger than {MAX_FILE_BYTES} bytes")
            else:
                files.append(rel)
        for name in dirs:
            if (root_path / name).is_symlink():
                problems.append(f"{(root_path / name).relative_to(src).as_posix()}: symlinks are not allowed")
        dirs[:] = sorted(d for d in dirs if not (root_path / d).is_symlink() and not d.startswith(".")
                         and d.lower() not in API_SKIPPED_DIRS)
    for required in (API_ENTRY, API_SMOKE):
        if required not in files:
            problems.append(f"{required}: required file of the shared runtime is missing")
    migrations = [rel for rel in files if rel.startswith(API_MIGRATIONS + "/")]
    if not migrations:
        problems.append(f"{API_MIGRATIONS}/: at least one D1 migration is required")
    problems += [f"{rel}: migrations are named like 0001_name.sql, directly in {API_MIGRATIONS}/"
                 for rel in migrations if not MIGRATION_NAME.match(rel[len(API_MIGRATIONS) + 1:])]
    if len(files) > MAX_API_FILES:
        problems.append(f"more than {MAX_API_FILES} files")
    if problems:
        raise GuardError(f"{src.name}/ is not deployable:\n  " + "\n  ".join(sorted(problems)))
    return sorted(files)


def bundle_api(app: Path, src: Path, dest: Path, sha: str) -> str:
    """Copy the shared runtime next to the app's declaration; return the bundle digest ('' = no API declared).

    Built once per release and reused by every environment, like the site.
    """
    if not SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    if site_declares_api(app) is None:
        return ""
    files = api_runtime_files(src)
    if dest.exists() and any(dest.iterdir()):
        raise GuardError(f"{dest} must be empty")
    for rel in files:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / rel, target, follow_symlinks=False)
    shutil.copyfile(app / SERVICE_FILE, dest / SERVICE_FILE, follow_symlinks=False)
    (dest / API_VERSION_FILE).write_text(json.dumps({"sha": sha}) + "\n", encoding="utf-8")
    return tree_digest(dest)


def bundle_migrations(api: Path) -> list[str]:
    return sorted(path.name for path in (api / API_MIGRATIONS).glob("*.sql"))


def verify_api_bundle(api: Path, site: Path, sha: str, api_digest: str) -> dict:
    """The bundle is the one built for this commit and belongs to this site. Returns the declaration."""
    if not api_digest or tree_digest(api) != api_digest:
        raise GuardError("the API bundle to deploy is not the staged artifact (digest mismatch)")
    try:
        staged = json.loads((api / API_VERSION_FILE).read_text(encoding="utf-8")).get("sha")
    except (OSError, ValueError, AttributeError):
        staged = None
    if staged != sha:
        raise GuardError("the API bundle was built for a different commit")
    declared = site_declares_api(site)
    if declared is None:
        raise GuardError("the site does not declare the government API; no API is deployed for it")
    if (api / SERVICE_FILE).read_bytes() != (site / SERVICE_FILE).read_bytes():
        raise GuardError("the API bundle and the site carry different declarations")
    if not (api / API_ENTRY).is_file() or not (api / API_SMOKE).is_file() or not bundle_migrations(api):
        raise GuardError("the API bundle is incomplete")
    return declared


def api_deploy_token(env: Mapping[str, str]) -> str:
    return next((env[name] for name in API_DEPLOY_TOKENS if env.get(name, "").strip()), "")


def load_api_target(env: Mapping[str, str], name: str) -> ApiTarget:
    """The API settings of one environment, or GuardError. Read only for an app that declares the API.

    Missing values say "not possible yet" (provisioning is a separate step,
    done by the administrator); wrong values are errors of their own.
    """
    if name not in API_WORKERS:
        raise GuardError(f"unknown environment: {name}")
    missing = [var for var in (*API_VARS, *API_TOKENS) if not env.get(var, "").strip()]
    if not api_deploy_token(env):
        missing.append(" or ".join(API_DEPLOY_TOKENS))
    if missing:
        raise GuardError("a release was requested but is not possible yet: the app declares the government API and "
                         f"the {name} environment has no value for " + ", ".join(missing)
                         + f". Nothing was deployed to {name}")
    worker, url, database_id = (env[var].strip() for var in API_VARS)
    if worker != API_WORKERS[name]:
        raise GuardError(f"GOV_API_WORKER of {name} must be {API_WORKERS[name]}")
    if not D1_ID.match(database_id):
        raise GuardError("GOV_D1_DATABASE_ID must be the id of the D1 database (lower-case UUID)")
    try:
        host = site_host(url)
    except GuardError as error:
        raise GuardError(f"GOV_API_URL: {error}") from None
    pages = set()
    for other in (DEV, PRODUCTION):
        try:
            pages.add(site_host(env.get(target_vars(other)[1], "")))
        except GuardError:
            pass
    # Only the Worker's canonical address: it is the one wrangler reports for the deployment made with this
    # job's own Cloudflare credentials (deployed_worker_url), so the resident tokens can be bound to it.
    if host in pages or not host.endswith(".workers.dev") or host.count(".") != 3 or host.split(".")[0] != worker:
        raise GuardError(f"GOV_API_URL of {name} must be https://{worker}.<account subdomain>.workers.dev")
    tokens = [env[var] for var in API_TOKENS]
    if not all(DEMO_TOKEN.match(token) for token in tokens):
        raise GuardError(" and ".join(API_TOKENS) + " must be 32 to 256 printable ASCII characters without spaces")
    others = {env.get(var, "") for var in ("CLOUDFLARE_API_TOKEN", "GOV_API_DEPLOY_TOKEN", "CF_ACCESS_CLIENT_SECRET")}
    if tokens[0] == tokens[1] or others & set(tokens):
        raise GuardError(" and ".join(API_TOKENS) + " must be two different values used for nothing else")
    return ApiTarget(name, worker, url.strip().rstrip("/"), database_id)


def wrangler_config(target: ApiTarget, sha: str, service_config: str) -> dict:
    """The whole wrangler configuration: nothing of it is read from the repository.

    Secrets are not in it. The Worker's GOV_DEMO_AGENT_TOKEN_A/B are set once
    on the Worker by the administrator and survive every deploy.
    """
    return {
        "name": target.worker,
        "main": f"api/{API_ENTRY}",
        "compatibility_date": COMPATIBILITY_DATE,
        "workers_dev": True,
        "send_metrics": False,
        "vars": {"RELEASE_SHA": sha, "SERVICE_CONFIG": service_config},
        "d1_databases": [{"binding": D1_BINDING, "database_name": target.worker, "database_id": target.database_id,
                          "migrations_dir": f"api/{API_MIGRATIONS}"}],
    }


def api_child_env(env: Mapping[str, str], token: str) -> dict[str, str]:
    """Environment of wrangler for the API: the deploy token and nothing else that is secret."""
    child = {k: v for k, v in env.items() if not k.startswith(("CF_ACCESS_", "GOV_"))}
    child.update(CLOUDFLARE_API_TOKEN=token, WRANGLER_SEND_METRICS="false", CI="true")
    return child


def run_api_wrangler(args: list[str], cwd: Path, env: Mapping[str, str]) -> str:
    """One pinned wrangler command in the prepared directory. Returns its standard output."""
    proc = subprocess.run(["npx", "--yes", WRANGLER, *args], cwd=cwd, env=dict(env),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    print(proc.stdout)
    print(proc.stderr, file=sys.stderr)
    if proc.returncode != 0:
        raise GuardError(f"wrangler {' '.join(args[:3])} failed (exit {proc.returncode})")
    return proc.stdout


def deployed_worker_url(log_text: str, target: ApiTarget) -> str:
    """The address wrangler reports for the Worker it just deployed; it must be the configured one.

    This is what ties GOV_API_URL to the deployment made with this job's own
    Cloudflare credentials. A URL in another account, or one that merely
    carries the Worker's name, is not reported by that deployment, so nothing
    with a credential (the smoke client) is ever sent to it.
    """
    urls = sorted(set(WORKERS_DEV_URL.findall(log_text)))
    if urls != [target.url]:
        raise GuardError(f"GOV_API_URL of {target.name} is not the address wrangler reported for the deployed "
                         f"Worker (reported: {len(urls)}); the smoke client was not run")
    return urls[0]


def redact(text: str, secrets: tuple[str, ...]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def api_health(target: ApiTarget, sha: str, fetch: Fetch = http_get, secrets: tuple[str, ...] = (),
               procedures: list[str] | None = None, contract: int | None = None) -> tuple[bool, str]:
    """(the API is healthy for exactly this commit, detail). Sent without any credential, redirects not followed.

    Healthy is the Worker's own judgement (`ok`: release, declaration, resident
    tokens and database all in place) plus what this release can compare: the
    commit, the applied D1 schema being the one this code expects, and the
    declared procedures and contract version (the workflows themselves are
    compared by the smoke client). Only the names of failing checks are reported.
    """
    try:
        status, _, body = fetch(f"https://{target.host}{HEALTH_PATH}")
    except (urllib.error.URLError, OSError) as error:
        return False, f"request failed: {type(error).__name__}"
    text = body.decode("utf-8", errors="replace")
    if any(secret and secret in text for secret in secrets):
        raise GuardError(f"{HEALTH_PATH} of {target.name} answers with a credential")
    try:
        data = json.loads(text)
        checks = data.get("checks")
    except (ValueError, AttributeError):
        return False, f"HTTP {status}, {HEALTH_PATH} is not the expected JSON"
    if not isinstance(checks, dict):
        return False, f"HTTP {status}, {HEALTH_PATH} is not the expected JSON"
    failing = sorted(str(name)[:40] for name, passed in checks.items() if passed is not True)
    if status != 200 or data.get("ok") is not True or failing:
        return False, f"HTTP {status}, not healthy" + (": " + ", ".join(failing[:8]) if failing else "")
    if data.get("sha") != sha:
        return False, f"{HEALTH_PATH} does not report this commit"
    schema = data.get("schema_version")
    if (type(schema) is not int or schema != data.get("expected_schema_version")
            or checks.get("database") is not True):
        return False, "the D1 schema is not the one this commit expects (migrations)"
    if procedures is not None and data.get("procedures") != procedures:
        return False, "the API does not offer exactly the declared procedures"
    if contract is not None and (type(data.get("contract_version")) is not int or data["contract_version"] != contract):
        return False, "the API does not run the declared contract version"
    return True, f"serves {sha}, schema {schema}"


def probe_api(target: ApiTarget, sha: str, fetch: Fetch = http_get, sleep: Sleep = time.sleep,
              attempts: int = 6, delay: float = 10.0, secrets: tuple[str, ...] = (),
              procedures: list[str] | None = None, contract: int | None = None) -> None:
    detail = "no attempt made"
    for attempt in range(attempts):
        if attempt:
            sleep(delay)
        ok, detail = api_health(target, sha, fetch, secrets, procedures, contract)
        if ok:
            return
    raise GuardError(f"the government API of {target.name} is not healthy for {sha[:12]}: {detail}")


def run_smoke(api: Path, target: ApiTarget, sha: str, env: Mapping[str, str]) -> None:
    """Run the runtime's own smoke client against one environment.

    It is the bundled gov_api/smoke.mjs, given only: the URL of this
    environment (already shown to serve this commit, so the two resident
    tokens go to that origin only), the two tokens, the commit and the
    declaration it must find offered.
    """
    tokens = tuple(env.get(var, "") for var in API_TOKENS)
    child = {"PATH": env.get("PATH", ""), "HOME": env.get("HOME", ""), "GOV_API_URL": target.url,
             "RELEASE_SHA": sha, "SERVICE_CONFIG": service_config_text(api / SERVICE_FILE),
             **dict(zip(API_TOKENS, tokens))}
    try:
        proc = subprocess.run(["node", API_SMOKE], cwd=api, env=child, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, timeout=SMOKE_TIMEOUT)
    except FileNotFoundError:
        raise GuardError("node is required for the API smoke client") from None
    except subprocess.TimeoutExpired:
        raise GuardError(f"the API smoke client did not finish on {target.name} in {SMOKE_TIMEOUT} seconds") from None
    print(redact(proc.stdout or "", tokens)[-6000:])
    if proc.returncode != 0:
        raise GuardError(f"the API smoke client failed on {target.name} (exit {proc.returncode})")


ApiWrangler = Callable[[list[str], Path, Mapping[str, str]], str]
Smoke = Callable[[Path, ApiTarget, str, Mapping[str, str]], None]


def check_api_result(result: object, name: str, sha: str, digest: str) -> str:
    """The proof of one environment's API deployment for this commit and site. Returns the bundle digest."""
    if not isinstance(result, Mapping) or result.get("version") != 1:
        raise GuardError(f"the site declares the government API, which was not deployed and proven on {name}")
    if result.get("environment") != name:
        raise GuardError("the API proof is from a different environment")
    if result.get("sha") != sha or result.get("digest") != digest:
        raise GuardError("the API proof is for a different commit or site")
    api_digest, migrations = result.get("api_digest"), result.get("migrations")
    if (not isinstance(api_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", api_digest)
            or result.get("worker") != API_WORKERS[name] or not D1_ID.match(str(result.get("database_id")))
            or not isinstance(migrations, list) or not migrations
            or result.get("health") != "verified" or result.get("smoke") != "passed"):
        raise GuardError(f"the API proof of {name} is incomplete: migrations, commit-bound health and the smoke "
                         "client are all required")
    try:
        site_host(str(result.get("url")))
    except GuardError:
        raise GuardError("the API proof names no valid URL") from None
    return api_digest


def deploy_api(env: Mapping[str, str], name: str, api: Path, site: Path, sha: str, digest: str, api_digest: str,
               verdict: Mapping[str, Any] | None = None, prs: list[int] | None = None,
               wrangler: ApiWrangler = run_api_wrangler, smoke: Smoke = run_smoke,
               fetch: Fetch = http_get, sleep: Sleep = time.sleep) -> dict:
    """Migrate, deploy and prove the government API of one environment.

    Order: every check that needs no network -> D1 migrations -> Worker ->
    wrangler must report the configured URL as the deployed Worker's address ->
    /health (no credential sent): healthy, this commit, the D1 schema this code
    expects, the declared procedures -> the smoke client with the two resident
    tokens (real reads and writes) -> /health again. Production additionally
    needs the dev verdict for this very bundle, and must be a different Worker,
    URL and database than dev.
    """
    if name not in ENV_PREFIX:
        raise GuardError(f"unknown environment: {name}")
    if not SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    targets = load_config(env, (DEV, PRODUCTION) if name == PRODUCTION else (DEV,))
    target = load_api_target(env, name)
    verify_site(site, sha, digest)
    declared = verify_api_bundle(api, site, sha, api_digest)
    if name == PRODUCTION:
        authorize_production(verdict, sha, prs or [], digest, targets[DEV], api_digest)
        proven = (verdict or {}).get("api") or {}
        if (proven.get("worker") == target.worker or proven.get("database_id") == target.database_id
                or site_host(str(proven.get("url"))) == target.host):
            raise GuardError("production must use a different Worker, URL and D1 database than dev")
    staged = bundle_migrations(api)
    procedures = list(declared["procedures"])
    tokens = tuple(env[var] for var in API_TOKENS)
    child = api_child_env(env, api_deploy_token(env))
    with tempfile.TemporaryDirectory() as work_dir:
        # Nothing but the verified bundle and the generated configuration is in wrangler's reach.
        work = Path(work_dir)
        shutil.copytree(api, work / "api")
        config = wrangler_config(target, sha, service_config_text(api / SERVICE_FILE))
        (work / "wrangler.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        wrangler(["d1", "migrations", "apply", target.worker, "--remote", "--config", "wrangler.json"], work, child)
        deployed_worker_url(wrangler(["deploy", "--config", "wrangler.json"], work, child), target)
    probe_api(target, sha, fetch, sleep, secrets=tokens, procedures=procedures, contract=declared["version"])
    smoke(api, target, sha, env)
    probe_api(target, sha, fetch, sleep, attempts=1, secrets=tokens, procedures=procedures, contract=declared["version"])
    return {"version": 1, "environment": name, "sha": sha, "digest": digest, "api_digest": api_digest,
            "worker": target.worker, "url": target.url, "database_id": target.database_id,
            "procedures": procedures, "contract": declared["version"], "migrations": staged, "health": "verified",
            "smoke": "passed"}


# ------------------------------------------------------- dev verification


def run_check(target: Target, check: Mapping[str, Any], token: AccessToken, fetch: Fetch,
              api: Mapping[str, Any] | None = None) -> dict:
    if check == API_CHECK:  # proven by the `api` step of this run; nothing about it is read from the page
        return {"name": check["name"], "path": "(government API)", "api": True, "ok": api is not None,
                "detail": "" if api is not None else "the government API was not deployed and proven on dev"}
    result = {"name": check["name"], "path": check["path"], "expected_status": check["status"],
              "status": None, "missing": [], "ok": False, "detail": ""}
    try:
        status, _, body = site_get(target, check["path"], token, fetch)
    except (urllib.error.URLError, OSError) as error:
        result["detail"] = f"request failed: {type(error).__name__}"
        return result
    text = body.decode("utf-8", errors="replace")
    missing = [expected for expected in check["contains"] if expected not in text]
    result.update(status=status, missing=missing, ok=status == check["status"] and not missing)
    if status != check["status"]:
        result["detail"] = f"HTTP {status}, expected {check['status']}"
    elif missing:
        result["detail"] = "expected text not found"
    return result


def verify_release(target: Target, sha: str, digest: str, prs: list[int], checks_dir: Path,
                   token: AccessToken | None, fetch: Fetch = http_get, sleep: Sleep = time.sleep,
                   attempts: int = 6, delay: float = 10.0, api: Mapping[str, Any] | None = None) -> dict:
    """Check every selected PR against the live dev site. Never raises for a failed check.

    The verdict is 'verified' only if dev served this commit before and after
    the checks, every PR has declared checks, and every check passed. `api` is
    the proven API deployment of dev (check_api_result) when the app declares
    one: it is recorded in the verdict and must still answer for this commit.
    """
    verdict: dict[str, Any] = {"version": 1, "sha": sha, "digest": digest, "dev_url": target.url,
                               "prs": list(prs), "results": [], "verified": False, "reason": ""}
    if api is not None:
        verdict["api"] = dict(api)
    declared: dict[int, list[dict]] = {}
    for number in prs:
        try:
            declared[number] = load_checks(checks_dir, number, resolved=True)
        except GuardError as error:
            verdict["results"].append({"pr": number, "status": "undefined", "detail": str(error), "checks": []})
    if not prs:
        verdict["reason"] = "no pull request was selected"
        return verdict
    if token is None:
        verdict["reason"] = "the Access service token of dev is not set; nothing could be checked"
    else:
        try:
            probe_content(target, sha, token, attempts, delay, fetch, sleep)
        except GuardError as error:
            verdict["reason"] = str(error)
    if verdict["reason"] or token is None:
        verdict["results"] += [{"pr": n, "status": "not-run", "detail": verdict["reason"], "checks": []}
                               for n in declared]
        verdict["results"].sort(key=lambda item: item["pr"])
        return verdict

    for number, checks in declared.items():
        results = [run_check(target, check, token, fetch, api) for check in checks]
        status = "passed" if results and all(item["ok"] for item in results) else "failed"
        verdict["results"].append({"pr": number, "status": status, "detail": "", "checks": results})
    verdict["results"].sort(key=lambda item: item["pr"])

    served, detail = served_sha(target, token, fetch)
    api_ok, api_detail = (True, "") if api is None else api_health(
        ApiTarget(DEV, str(api.get("worker")), str(api.get("url")), str(api.get("database_id"))), sha, fetch)
    if served != sha:
        verdict["reason"] = f"dev changed during the verification ({detail}); the results are void"
    elif not api_ok:
        verdict["reason"] = f"dev changed during the verification (API: {api_detail}); the results are void"
    elif all(item["status"] == "passed" for item in verdict["results"]) and len(verdict["results"]) == len(prs):
        verdict["verified"] = True
    else:
        bad = [f"#{item['pr']} {item['status']}" for item in verdict["results"] if item["status"] != "passed"]
        verdict["reason"] = "not every pull request was verified: " + ", ".join(bad)
    return verdict


def authorize_production(verdict: Mapping[str, Any] | None, sha: str, prs: list[int], digest: str,
                         dev: Target, api_digest: str = "") -> None:
    """Production is only reachable with a verdict for exactly this release.

    `api_digest`: the API bundle of a site that declares the government API.
    Then the verdict must also hold dev's proven API deployment of that bundle;
    a verdict about an API the site does not declare is refused as well.
    """
    if not isinstance(verdict, Mapping) or verdict.get("version") != 1:
        raise GuardError("production needs the verdict of the dev verification")
    if verdict.get("verified") is not True:
        raise GuardError("the dev verification did not succeed: " + str(verdict.get("reason", "")))
    if verdict.get("sha") != sha:
        raise GuardError("the verdict is for a different commit")
    if verdict.get("digest") != digest:
        raise GuardError("the verdict is for a different artifact")
    if verdict.get("dev_url") != dev.url:
        raise GuardError("the verdict was not produced on the dev environment")
    if not prs or verdict.get("prs") != sorted(prs):
        raise GuardError("the verdict is for a different set of pull requests")
    results = verdict.get("results")
    if not isinstance(results, list) or sorted(item.get("pr") for item in results) != sorted(prs):
        raise GuardError("the verdict does not cover every pull request exactly once")
    for item in results:
        checks = item.get("checks")
        if item.get("status") != "passed" or not checks or not all(check.get("ok") is True for check in checks):
            raise GuardError(f"#{item.get('pr')} was not verified on dev")
    if not api_digest and any(check.get("api") for item in results for check in item["checks"]):
        raise GuardError("the verdict rests on a government API that this site does not declare")
    if api_digest:
        try:
            proven = check_api_result(verdict.get("api"), DEV, sha, digest)
        except GuardError as error:
            raise GuardError(f"the government API was not verified on dev: {error}") from None
        if proven != api_digest:
            raise GuardError("the verdict is for a different API bundle")
    elif verdict.get("api") is not None:
        raise GuardError("the verdict covers a government API that this site does not declare")


# ---------------------------------------------------------------------- CLI


def report_idle(mode: str, reasons: list[str]) -> None:
    lines = "\n".join(f"- {reason}" for reason in reasons)
    print(f"{mode}, nothing is deployed:\n{lines}")
    summarize(f"### Release: {mode}\n\nNothing was deployed.\n\n{lines}")


def cmd_plan(args: argparse.Namespace) -> None:
    mode, reasons = plan(os.environ, args.event, Path(args.app))
    emit_output(mode=mode)
    if reasons:
        report_idle(mode, reasons)


def cmd_factory_plan(args: argparse.Namespace) -> None:
    mode, reasons = factory_plan(os.environ, args.event, Path(args.demo))
    emit_output(mode=mode)
    if reasons:
        report_idle(mode, reasons)


def cmd_stage_factory(args: argparse.Namespace) -> None:
    dest = Path(args.dest)
    digest = stage_factory(Path(args.src), dest, args.sha)
    emit_output(digest=digest)


def cmd_deploy_factory(args: argparse.Namespace) -> None:
    site = Path(args.site)
    result = deploy_factory_site(os.environ, site, args.sha, args.digest,
                                 wrangler=run_wrangler, fetch=http_get, sleep=time.sleep)
    emit_output(url=result["url"], deployment_url=result["deployment_url"])
    summarize(
        f"### Factory dashboard deployed\n\n"
        f"| Site | {result['url']} |\n"
        f"| Deployment | {result['deployment_url']} |\n"
        f"| Commit | `{result['sha']}` |\n"
        f"| Public HTTP check | {result['content']} |\n"
    )


def cmd_candidate(args: argparse.Namespace) -> None:
    try:
        info = check_release_candidate(Repo(args.repo, Path.cwd()), args.sha, required_check(os.environ),
                                       Path(args.checks_dir), Path(args.app))
    except Skip as skip:
        emit_output(mode="skipped")
        report_idle("skipped", [str(skip)])
        return
    write_checks(Path(args.out_checks), info["prs"])
    emit_output(mode="release", prs=" ".join(str(r["number"]) for r in info["prs"]), base=info["base"])
    rows = "\n".join(
        f"| #{r['number']} | {cell(', '.join(f'#{i}' for i in r['issues']) or '-')} | `{r['merge_sha'][:12]}` "
        f"| `{r['head_sha'][:12]}` | {cell(r['ci'])} | {len(r['checks'])} from {cell(r['source'])} |"
        for r in info["prs"]
    )
    base = f"`{info['base']}`" if info["base"] else "none (first release: all app history is covered)"
    summarize(
        f"### Candidate `{args.sha}`\n\nProduction version compared with: {base}\n\n"
        "| Pull request | Issues | Merge commit | Head | CI | Checks |\n|---|---|---|---|---|---|\n" + rows
    )


def cmd_stage(args: argparse.Namespace) -> None:
    dest = Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)
    digest = stage(Path(args.src), dest, args.sha)
    emit_output(digest=digest)
    summarize(f"Staged `{args.src}/` only. Site digest `{digest}`.")


def cmd_bundle_api(args: argparse.Namespace) -> None:
    dest = Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)
    api_digest = bundle_api(Path(args.app), Path(args.src), dest, args.sha)
    emit_output(api="true" if api_digest else "false", api_digest=api_digest)
    if api_digest:
        declared = site_declares_api(Path(args.app)) or {}
        summarize(f"`{args.app}/{SERVICE_FILE}` declares the government API "
                  f"({', '.join(f'`{p}`' for p in declared.get('procedures', []))}). "
                  f"Bundled `{args.src}/` once. API bundle digest `{api_digest}`.")
    else:
        print(f"{args.app}/{SERVICE_FILE} does not exist: a static site, no API is bundled or deployed")


def cmd_api(args: argparse.Namespace) -> None:
    verdict = _read_json(args.verdict) if args.verdict else None
    prs = parse_prs(args.prs) if args.env == PRODUCTION else None
    result = deploy_api(os.environ, args.env, Path(args.api), Path(args.site), args.sha, args.digest,
                        args.api_digest, verdict=verdict, prs=prs)
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    emit_output(api_url=result["url"])
    summarize(
        f"### Government API on `{result['environment']}`\n\n"
        "| Item | Value |\n|---|---|\n"
        f"| Commit | `{result['sha']}` |\n"
        f"| API bundle digest | `{result['api_digest']}` |\n"
        f"| Worker / D1 | `{result['worker']}` |\n"
        f"| URL | {result['url']} |\n"
        f"| Procedures | {cell(', '.join(result['procedures']))} |\n"
        f"| D1 migrations of this commit | {len(result['migrations'])} applied; schema confirmed by `/health` |\n"
        f"| `/health`: healthy, this commit, declared procedures | {result['health']} |\n"
        f"| Smoke client (two residents, persistence) | {result['smoke']} |"
    )


def _read_json(path: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise GuardError(f"cannot read {path}") from None


def _read_optional(path: str) -> Any:
    """The API proof of this job, or None when the `api` step did not run (a static site)."""
    return _read_json(path) if path and Path(path).exists() else None


def cmd_deploy(args: argparse.Namespace) -> None:
    verdict = _read_json(args.verdict) if args.verdict else None
    prs = parse_prs(args.prs) if args.env == PRODUCTION else None
    result = deploy_site(os.environ, args.env, Path(args.site), args.sha, args.digest,
                         verdict=verdict, prs=prs, require_content=args.require_content,
                         wrangler=run_wrangler, fetch=http_get, sleep=time.sleep,
                         api_result=_read_optional(args.api_result))
    emit_output(url=result["url"], deployment_url=result["deployment_url"])
    summarize(
        f"### Deployed to `{result['environment']}`\n\n"
        "| Item | Value |\n|---|---|\n"
        f"| Commit | `{result['sha']}` |\n"
        f"| Site digest | `{result['digest']}` |\n"
        f"| Pages project | `{result['project']}` |\n"
        f"| URL (team login required) | {result['url']} |\n"
        f"| This deployment | {result['deployment_url']} |\n"
        f"| Served commit checked | {result['content']} |"
    )


def cmd_verify(args: argparse.Namespace) -> None:
    target = load_config(os.environ, (DEV,))[DEV]
    prs = parse_prs(args.prs)
    api = None
    if args.api_digest:  # the candidate bundled an API: its proof on dev is part of the verdict
        api = _read_optional(args.api_result)
        if check_api_result(api, DEV, args.sha, args.digest) != args.api_digest:
            raise GuardError("the API proof is for a different API bundle")
    verdict = verify_release(target, args.sha, args.digest, prs, Path(args.checks_dir),
                             AccessToken.from_env(os.environ), fetch=http_get, sleep=time.sleep, api=api)
    Path(args.out).write_text(json.dumps(verdict, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    rows = []
    for item in verdict["results"]:
        if not item["checks"]:
            rows.append(f"| #{item['pr']} | {item['status']} | - | {cell(item['detail'])} |")
        for check in item["checks"]:
            outcome = "ok" if check["ok"] else "NG " + check["detail"]
            rows.append(f"| #{item['pr']} | {item['status']} | {cell(check['name'])} (`{check['path']}`) "
                        f"| {cell(outcome)} |")
    if api:
        rows.append(f"| API | proven | migrations {len(api['migrations'])}, `/health`, smoke client "
                    f"(`{api['api_digest'][:12]}`) | ok |")
    summarize(
        f"### Verification on dev: {'verified' if verdict['verified'] else 'NOT verified'}\n\n"
        f"Commit `{args.sha}` on {target.url}\n\n"
        "| Pull request | Result | Check | Outcome |\n|---|---|---|---|\n" + "\n".join(rows)
        + (f"\n\n{verdict['reason']}" if verdict["reason"] else "")
    )
    if not verdict["verified"]:
        raise GuardError("production is not started: " + (verdict["reason"] or "verification failed"))
    emit_output(verified="true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("plan")
    p.add_argument("--event", required=True)
    p.add_argument("--app", default="app")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("candidate")
    p.add_argument("--repo", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--checks-dir", default=CHECKS_DIR)
    p.add_argument("--out-checks", required=True)
    p.add_argument("--app", default="app")
    p.set_defaults(func=cmd_candidate)

    p = sub.add_parser("stage")
    p.add_argument("--src", default="app")
    p.add_argument("--dest", required=True)
    p.add_argument("--sha", required=True)
    p.set_defaults(func=cmd_stage)

    p = sub.add_parser("bundle-api")
    p.add_argument("--app", default="app")
    p.add_argument("--src", default=API_SOURCE)
    p.add_argument("--dest", required=True)
    p.add_argument("--sha", required=True)
    p.set_defaults(func=cmd_bundle_api)

    p = sub.add_parser("api")
    p.add_argument("--env", required=True, choices=(DEV, PRODUCTION))
    p.add_argument("--api", required=True)
    p.add_argument("--site", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--api-digest", required=True)
    p.add_argument("--verdict")
    p.add_argument("--prs", default="")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_api)

    p = sub.add_parser("deploy")
    p.add_argument("--env", required=True, choices=(DEV, PRODUCTION))
    p.add_argument("--site", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--verdict")
    p.add_argument("--prs", default="")
    p.add_argument("--require-content", action="store_true")
    p.add_argument("--api-result", default="", help="proof written by `api` for this environment (API apps only)")
    p.set_defaults(func=cmd_deploy)

    p = sub.add_parser("verify")
    p.add_argument("--sha", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--prs", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--checks-dir", default=CHECKS_DIR)
    p.add_argument("--api-digest", default="", help="digest of the API bundle ('' for a static site)")
    p.add_argument("--api-result", default="", help="proof written by `api --env dev`")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("factory-plan")
    p.add_argument("--event", required=True)
    p.add_argument("--demo", default=str(FACTORY_SRC))
    p.set_defaults(func=cmd_factory_plan)

    p = sub.add_parser("stage-factory")
    p.add_argument("--src", default=str(FACTORY_SRC))
    p.add_argument("--dest", required=True)
    p.add_argument("--sha", required=True)
    p.set_defaults(func=cmd_stage_factory)

    p = sub.add_parser("deploy-factory")
    p.add_argument("--site", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--digest", required=True)
    p.set_defaults(func=cmd_deploy_factory)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except GuardError as error:
        print("::error::" + str(error).replace("%", "%25").replace("\r", "").replace("\n", "%0A"))
        print(str(error), file=sys.stderr)
        summarize(f"### Release stopped\n\n```\n{error}\n```")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
