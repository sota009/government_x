#!/usr/bin/env python3
"""Guards for the two-stage (dev -> production) Cloudflare Pages release.

Standard library only. Called from .github/workflows/release.yml and runnable
locally. It reads GitHub through `gh api` (read-only), git history through
`git`, uploads through a pinned `wrangler pages deploy`, and sends plain HTTPS
GET requests to the two site URLs. It never calls the Cloudflare API itself.

Subcommands
  plan        decide the mode: waiting / dev (merge to main) / release
  candidate   check the commit (and, for a release, every selected PR)
  stage       copy app/ into a clean directory and print its digest
  deploy      deploy the staged site to one environment and confirm it
  verify      run the declared per-PR checks against the dev site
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

ISSUE_REF = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|refs?)\b[:\s]+"
    r"((?:#\d+)(?:\s*(?:,|and)?\s*#\d+)*)",
    re.IGNORECASE,
)
ACCOUNT_ID = re.compile(r"^[0-9a-f]{32}$")
PROJECT_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,56}[a-z0-9])?$")
TEAM_DOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.cloudflareaccess\.com$")
SHA = re.compile(r"^[0-9a-f]{40}$")
HOSTNAME = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
PAGES_URL = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.pages\.dev\b")
CHECK_PATH = re.compile(r"^/[A-Za-z0-9._~/-]*$")

Fetch = Callable[..., tuple[int, str, bytes]]
Sleep = Callable[[float], None]


class GuardError(Exception):
    """A condition that must stop the deployment."""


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


def plan(env: Mapping[str, str], event: str, app_dir: Path) -> tuple[str, list[str]]:
    """Return (mode, reasons). mode is 'waiting', 'dev' or 'release'.

    A merge to main only ever reaches dev, and waits quietly until dev is set
    up. A release was asked for by a person, so missing settings are an error.
    """
    if event not in ("push", "workflow_dispatch"):
        raise GuardError(f"unsupported event: {event}")
    names: tuple[str, ...] = (DEV,) if event == "push" else (DEV, PRODUCTION)
    reasons = []
    if not (app_dir / "index.html").is_file():
        reasons.append(f"{app_dir.name}/index.html does not exist yet")
    missing = missing_vars(env, names)
    if missing:
        reasons.append("repository variables not set: " + ", ".join(missing))
    if reasons:
        if event == "push":
            return "waiting", reasons
        raise GuardError("a release was requested but is not possible yet: " + "; ".join(reasons))
    load_config(env, names)
    return ("dev" if event == "push" else "release"), []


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
        proc = subprocess.run(["git", "rev-list", f"{base}..{sha}" if base else sha, "--", "app"],
                              capture_output=True, text=True, cwd=self.cwd)
        if proc.returncode != 0:
            raise GuardError(f"git could not list app changes: {proc.stderr.strip()[-300:]}")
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


def referenced_issues(text: str | None) -> list[int]:
    found: list[int] = []
    for match in ISSUE_REF.finditer(text or ""):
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


def select_merged_pull(pulls: list, sha: str, repo_name: str) -> dict:
    for pull in pulls:
        if is_merged_into_main(pull, repo_name) and pull.get("merge_commit_sha") == sha:
            return pull
    raise GuardError(
        f"{sha} is not the merge commit of a merged pull request into main; "
        "direct pushes are not deployed"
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


def check_push_candidate(repo: Repo, sha: str, required: str) -> dict:
    """A merge to main: the commit must be a merged PR whose CI succeeded."""
    pull = select_merged_pull(repo.api(f"commits/{sha}/pulls"), sha, repo.name)
    head = str((pull.get("head") or {}).get("sha", ""))
    passed = ci_passed(repo, head, required)
    return {"sha": sha, "base": "", "prs": [pull_record(pull, passed)]}


def pull_record(pull: Mapping[str, Any], passed: str) -> dict:
    return {
        "number": int(pull["number"]),
        "merge_sha": str(pull.get("merge_commit_sha", "")),
        "head_sha": str((pull.get("head") or {}).get("sha", "")),
        "ci": passed,
        "issues": referenced_issues(f"{pull.get('title', '')}\n{pull.get('body') or ''}"),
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
        raise GuardError("the release candidate is already the production version")
    if not repo.is_ancestor(base, sha):
        raise GuardError(f"production version {base[:12]} is not part of the candidate {sha[:12]}")
    return base


def check_release_candidate(repo: Repo, sha: str, prs: list[int], required: str,
                            checks_dir: Path) -> dict:
    """Everything that can be known before touching dev. Raises on any gap."""
    if not SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    if not prs:
        raise GuardError("no pull request was selected for the release")
    base = resolve_base(repo, sha)
    ci_passed(repo, sha, required)

    records, problems = [], []
    for number in prs:
        try:
            pull = repo.api(f"pulls/{number}")
            if not is_merged_into_main(pull, repo.name):
                raise GuardError("is not merged into main of this repository")
            merge_sha = str(pull["merge_commit_sha"])
            if not repo.is_ancestor(merge_sha, sha):
                raise GuardError(f"is not contained in the candidate {sha[:12]}")
            if base is not None and repo.is_ancestor(merge_sha, base):
                raise GuardError(f"is already in the production version {base[:12]}")
            passed = ci_passed(repo, str((pull.get("head") or {}).get("sha", "")), required)
            load_checks(checks_dir, number)
            records.append(pull_record(pull, passed))
        except GuardError as error:
            problems.append(f"#{number}: {error}")
    if problems:
        raise GuardError("release blocked:\n  " + "\n  ".join(problems))

    check_coverage(repo, base, sha, prs)
    check_own_checks(checks_dir, prs)
    return {"sha": sha, "base": base or "", "prs": records}


def check_coverage(repo: Repo, base: str | None, sha: str, prs: list[int]) -> None:
    """Every app/ change between production and the candidate must belong to a selected PR."""
    commits = repo.app_commits(base, sha)
    if len(commits) > MAX_APP_COMMITS:
        raise GuardError(f"more than {MAX_APP_COMMITS} app commits since production; release in smaller steps")
    if not commits:
        raise GuardError("the candidate has no app change since the production version; nothing to release")
    selected, unselected, direct = set(prs), set(), []
    for commit in commits:
        owners = {int(pull["number"]) for pull in repo.api(f"commits/{commit}/pulls")
                  if is_merged_into_main(pull, repo.name)}
        if not owners:
            direct.append(commit[:12])
        unselected |= owners - selected
    problems = []
    if unselected:
        problems.append(
            "app changes from pull requests that were not selected: "
            + ", ".join(f"#{n}" for n in sorted(unselected))
        )
    if direct:
        problems.append("app changes that belong to no merged pull request: " + ", ".join(direct))
    if problems:
        raise GuardError("the candidate contains unverified app changes; " + "; ".join(problems))


# ------------------------------------------------------- declared PR checks


def load_checks(checks_dir: Path, number: int) -> list[dict]:
    """Read <checks_dir>/<number>.json: what the PR must show on the dev site.

    Only a path, an expected status and expected texts can be declared. There
    is no way to declare a command.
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
    return [_valid_check(item, f"{where} check {index}") for index, item in enumerate(checks, 1)]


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


def check_own_checks(checks_dir: Path, prs: list[int]) -> None:
    """Pull requests may share assertions, but each needs at least one of its own.

    A PR whose every check is also declared by another PR of the release has
    not been verified on its own behaviour.
    """
    declared = {}
    for number in prs:
        declared[number] = {(check["path"], check["status"], tuple(sorted(check["contains"])))
                            for check in load_checks(checks_dir, number)}
    for number, own in declared.items():
        others = set().union(*(keys for other, keys in declared.items() if other != number))
        if not own - others:
            raise GuardError(
                f"#{number} declares no check of its own (every check is shared with another pull request)"
            )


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


def deploy_site(env: Mapping[str, str], name: str, site: Path, sha: str, digest: str,
                verdict: Mapping[str, Any] | None = None, prs: list[int] | None = None,
                require_content: bool = False, wrangler: Wrangler = run_wrangler,
                fetch: Fetch = http_get, sleep: Sleep = time.sleep) -> dict:
    """Deploy one environment. Production needs the verdict of the dev verification."""
    if name not in ENV_PREFIX:
        raise GuardError(f"unknown environment: {name}")
    if not SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    names: tuple[str, ...] = (DEV, PRODUCTION) if name == PRODUCTION else (DEV,)
    targets = load_config(env, names)
    target = targets[name]
    team = env["CF_ACCESS_TEAM_DOMAIN"]
    if name == PRODUCTION:
        authorize_production(verdict, sha, prs or [], digest, targets[DEV])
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


# ------------------------------------------------------- dev verification


def run_check(target: Target, check: Mapping[str, Any], token: AccessToken, fetch: Fetch) -> dict:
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
                   attempts: int = 6, delay: float = 10.0) -> dict:
    """Check every selected PR against the live dev site. Never raises for a failed check.

    The verdict is 'verified' only if dev served this commit before and after
    the checks, every PR has declared checks, and every check passed.
    """
    verdict: dict[str, Any] = {"version": 1, "sha": sha, "digest": digest, "dev_url": target.url,
                               "prs": list(prs), "results": [], "verified": False, "reason": ""}
    declared: dict[int, list[dict]] = {}
    for number in prs:
        try:
            declared[number] = load_checks(checks_dir, number)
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
        results = [run_check(target, check, token, fetch) for check in checks]
        status = "passed" if results and all(item["ok"] for item in results) else "failed"
        verdict["results"].append({"pr": number, "status": status, "detail": "", "checks": results})
    verdict["results"].sort(key=lambda item: item["pr"])

    served, detail = served_sha(target, token, fetch)
    if served != sha:
        verdict["reason"] = f"dev changed during the verification ({detail}); the results are void"
    elif all(item["status"] == "passed" for item in verdict["results"]) and len(verdict["results"]) == len(prs):
        verdict["verified"] = True
    else:
        bad = [f"#{item['pr']} {item['status']}" for item in verdict["results"] if item["status"] != "passed"]
        verdict["reason"] = "not every pull request was verified: " + ", ".join(bad)
    return verdict


def authorize_production(verdict: Mapping[str, Any] | None, sha: str, prs: list[int], digest: str,
                         dev: Target) -> None:
    """Production is only reachable with a verdict for exactly this release."""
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


# ---------------------------------------------------------------------- CLI


def cmd_plan(args: argparse.Namespace) -> None:
    mode, reasons = plan(os.environ, args.event, Path(args.app))
    emit_output(mode=mode)
    if mode == "waiting":
        lines = "\n".join(f"- {reason}" for reason in reasons)
        print("Waiting, nothing is deployed:\n" + lines)
        summarize("### Release: waiting\n\nNothing was deployed.\n\n" + lines)
    else:
        summarize(f"### Release: mode `{mode}`")


def cmd_candidate(args: argparse.Namespace) -> None:
    repo = Repo(args.repo, Path.cwd())
    required = required_check(os.environ)
    if args.mode == "release":
        prs = parse_prs(args.prs)
        info = check_release_candidate(repo, args.sha, prs, required, Path(args.checks_dir))
    else:
        info = check_push_candidate(repo, args.sha, required)
    numbers = [record["number"] for record in info["prs"]]
    emit_output(prs=" ".join(str(n) for n in numbers), base=info["base"])
    rows = "\n".join(
        f"| #{r['number']} | {cell(', '.join(f'#{i}' for i in r['issues']) or '-')} | `{r['merge_sha'][:12]}` "
        f"| `{r['head_sha'][:12]}` | {cell(r['ci'])} |"
        for r in info["prs"]
    )
    base = f"`{info['base']}`" if info["base"] else "none (first release: all app history is covered)"
    compared = f"Production version compared with: {base}\n\n" if args.mode == "release" else ""
    summarize(
        f"### Candidate `{args.sha}`\n\n{compared}"
        "| Pull request | Issues | Merge commit | Head | CI |\n|---|---|---|---|---|\n" + rows
    )


def cmd_stage(args: argparse.Namespace) -> None:
    dest = Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)
    digest = stage(Path(args.src), dest, args.sha)
    emit_output(digest=digest)
    summarize(f"Staged `{args.src}/` only. Site digest `{digest}`.")


def _read_json(path: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise GuardError(f"cannot read {path}") from None


def cmd_deploy(args: argparse.Namespace) -> None:
    verdict = _read_json(args.verdict) if args.verdict else None
    prs = parse_prs(args.prs) if args.env == PRODUCTION else None
    result = deploy_site(os.environ, args.env, Path(args.site), args.sha, args.digest,
                         verdict=verdict, prs=prs, require_content=args.require_content,
                         wrangler=run_wrangler, fetch=http_get, sleep=time.sleep)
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
    verdict = verify_release(target, args.sha, args.digest, prs, Path(args.checks_dir),
                             AccessToken.from_env(os.environ), fetch=http_get, sleep=time.sleep)
    Path(args.out).write_text(json.dumps(verdict, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    rows = []
    for item in verdict["results"]:
        if not item["checks"]:
            rows.append(f"| #{item['pr']} | {item['status']} | - | {cell(item['detail'])} |")
        for check in item["checks"]:
            outcome = "ok" if check["ok"] else "NG " + check["detail"]
            rows.append(f"| #{item['pr']} | {item['status']} | {cell(check['name'])} (`{check['path']}`) "
                        f"| {cell(outcome)} |")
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
    p.add_argument("--mode", required=True, choices=("dev", "release"))
    p.add_argument("--repo", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--prs", default="")
    p.add_argument("--checks-dir", default=CHECKS_DIR)
    p.set_defaults(func=cmd_candidate)

    p = sub.add_parser("stage")
    p.add_argument("--src", default="app")
    p.add_argument("--dest", required=True)
    p.add_argument("--sha", required=True)
    p.set_defaults(func=cmd_stage)

    p = sub.add_parser("deploy")
    p.add_argument("--env", required=True, choices=(DEV, PRODUCTION))
    p.add_argument("--site", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--verdict")
    p.add_argument("--prs", default="")
    p.add_argument("--require-content", action="store_true")
    p.set_defaults(func=cmd_deploy)

    p = sub.add_parser("verify")
    p.add_argument("--sha", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--prs", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--checks-dir", default=CHECKS_DIR)
    p.set_defaults(func=cmd_verify)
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
