#!/usr/bin/env python3
"""Guards for the team-only Cloudflare Pages demo deployment.

Standard library only. Called from .github/workflows/deploy-demo.yml and
runnable locally. This script never talks to the Cloudflare API: it only
reads local files and sends plain HTTPS GET requests to the demo URL.

Subcommands
  gate            decide "waiting" (not configured yet) or "ready"
  verify-merge    require a merged PR into main whose checks all passed
  stage           copy app/ into a clean directory after static-only checks
  probe           check that a URL is behind the team's Cloudflare Access
  probe-content   fetch demo-version.json with an Access service token
  deployment-url  extract the per-deployment URL from wrangler output
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REQUIRED_VARS = (
    "CLOUDFLARE_ACCOUNT_ID",
    "CF_PAGES_PROJECT",
    "DEMO_URL",
    "CF_ACCESS_TEAM_DOMAIN",
)
# The check that proves a pull request was verified: job "factory-ci" of the
# regular CI workflow. DEMO_REQUIRED_CHECK overrides the name only if it changes.
DEFAULT_REQUIRED_CHECK = "factory-ci"
REQUIRED_CHECK_APP = "github-actions"


def required_check(env) -> str:
    return env.get("DEMO_REQUIRED_CHECK", "") or DEFAULT_REQUIRED_CHECK
ENABLE_VAR = "DEMO_DEPLOY_ENABLED"
VERSION_FILE = "demo-version.json"
USER_AGENT = "demo-deploy-probe/1"

ALLOWED_EXTENSIONS = frozenset(
    ".html .css .js .mjs .json .svg .png .jpg .jpeg .gif .webp .avif .ico "
    ".txt .woff .woff2 .webmanifest".split()
)
# Pages control files change routing, headers or run server-side code. The
# demo is plain static assets, so none of them is accepted from app/.
FORBIDDEN_NAMES = frozenset(
    {"_worker.js", "_routes.json", "_headers", "_redirects", VERSION_FILE}
)
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_FILES = 20000

OK_CONCLUSIONS = frozenset({"success", "skipped", "neutral"})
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


class GuardError(Exception):
    """A condition that must stop the deployment."""


# ---------------------------------------------------------------- reporting


def emit_output(**values: str) -> None:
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


# --------------------------------------------------------------- validation


def validate_demo_url(url: str) -> urllib.parse.SplitResult:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise GuardError("DEMO_URL must start with https://")
    try:
        port = parts.port
    except ValueError:
        raise GuardError("DEMO_URL has an invalid port") from None
    if not parts.hostname or parts.username or parts.password or port:
        raise GuardError("DEMO_URL must be a plain https host without credentials or port")
    if not HOSTNAME.match(parts.hostname):
        raise GuardError("DEMO_URL must use a DNS host name (not an IP address or a bare name)")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise GuardError("DEMO_URL must be the site root (no path, query or fragment)")
    return parts


def demo_host(url: str) -> str:
    """Validate the demo URL and return its host name (never None)."""
    host = validate_demo_url(url).hostname
    if host is None:  # unreachable after validation; narrows the type
        raise GuardError("DEMO_URL has no host")
    return host


def validate_config(env: dict) -> list:
    """Return problems in the configured values (names only, never values)."""
    problems = []
    if not ACCOUNT_ID.match(env.get("CLOUDFLARE_ACCOUNT_ID", "")):
        problems.append("CLOUDFLARE_ACCOUNT_ID must be the 32-character hex account id")
    if not PROJECT_NAME.match(env.get("CF_PAGES_PROJECT", "")):
        problems.append("CF_PAGES_PROJECT must be an existing Pages project name (a-z, 0-9, -)")
    if not TEAM_DOMAIN.match(env.get("CF_ACCESS_TEAM_DOMAIN", "")):
        problems.append("CF_ACCESS_TEAM_DOMAIN must look like <team>.cloudflareaccess.com")
    check = env.get("DEMO_REQUIRED_CHECK", "")
    if check != check.strip() or not check.isprintable():
        problems.append("DEMO_REQUIRED_CHECK must be the exact one-line name of the required check")
    try:
        validate_demo_url(env.get("DEMO_URL", ""))
    except GuardError as error:
        problems.append(str(error))
    return problems


def gate(env: dict, app_dir: Path) -> tuple:
    """Return (status, reasons). status is 'waiting' or 'ready'.

    Raises GuardError when deployment was switched on with broken settings.
    """
    reasons = []
    if not (app_dir / "index.html").is_file():
        reasons.append(f"{app_dir.name}/index.html does not exist yet")
    if env.get(ENABLE_VAR, "").strip().lower() != "true":
        reasons.append(f"repository variable {ENABLE_VAR} is not 'true'")
    missing = [name for name in REQUIRED_VARS if not env.get(name, "").strip()]
    if missing:
        reasons.append("repository variables not set: " + ", ".join(missing))
    if reasons:
        return "waiting", reasons
    problems = validate_config(env)
    if problems:
        raise GuardError("; ".join(problems))
    return "ready", []


# ------------------------------------------------------------- merge checks


def referenced_issues(text: str) -> list:
    found = []
    for match in ISSUE_REF.finditer(text or ""):
        for number in re.findall(r"#(\d+)", match.group(1)):
            if int(number) not in found:
                found.append(int(number))
    return found


def select_merged_pull(pulls: list, sha: str, base: str = "main") -> dict:
    for pull in pulls:
        if (
            pull.get("merged_at")
            and pull.get("base", {}).get("ref") == base
            and pull.get("merge_commit_sha") == sha
        ):
            return pull
    raise GuardError(
        f"{sha} is not the merge commit of a merged pull request into {base}; "
        "direct pushes are not deployed"
    )


def verify_checks(check_runs: list, required: str, app: str = REQUIRED_CHECK_APP,
                  total: int | None = None) -> list:
    """Require the named check, issued by the expected app, to have succeeded.

    An unrelated success, or a skipped/neutral required check, is not enough.
    Any other check on the same commit must not have failed either.
    """
    if total is not None and total != len(check_runs):
        raise GuardError("could not read every check run of the pull request head")
    issued = [run for run in check_runs if run.get("name") == required
              and (run.get("app") or {}).get("slug") == app]
    if not issued:
        raise GuardError(
            f"required check '{required}' from '{app}' did not run on the pull request head; "
            "it was not verified"
        )
    not_success = [run for run in issued
                   if run.get("status") != "completed" or run.get("conclusion") != "success"]
    if not_success:
        run = not_success[0]
        raise GuardError(
            f"required check '{required}' is {run.get('status')}/{run.get('conclusion')}, not success"
        )
    bad = [
        f"{run.get('name')}: {run.get('status')}/{run.get('conclusion')}"
        for run in check_runs
        if run.get("status") != "completed" or run.get("conclusion") not in OK_CONCLUSIONS
    ]
    if bad:
        raise GuardError("checks on the merged pull request did not pass: " + "; ".join(bad))
    return [f"{required} ({app})"]


# ------------------------------------------------------------------ staging


def check_static_tree(src: Path) -> list:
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


def stage(src: Path, dest: Path, sha: str) -> list:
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
    return files


# ------------------------------------------------------------------ probing


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - never follow
        return None


def http_get(url: str, headers: dict | None = None, timeout: float = 15.0) -> tuple:
    """GET without following redirects. Returns (status, location, body)."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.headers.get("Location", ""), response.read(65536)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.headers.get("Location", ""), b""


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
                    fetch=http_get, sleep=time.sleep) -> str:
    """Return 'protected', or raise. A public answer fails at once."""
    validate_demo_url(url)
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


def probe_content(url: str, sha: str, client_id: str, client_secret: str, allowed_host: str,
                  attempts: int = 6, delay: float = 10.0, fetch=http_get,
                  sleep=time.sleep) -> None:
    """Confirm that the deployed site serves this commit, using a service token.

    The token is sent to exactly one place: https://<allowed_host>/demo-version.json.
    allowed_host is approved in advance next to the secret, and must be the demo
    host itself. Redirects are never followed, so the token is not forwarded.
    """
    host = demo_host(url)
    if not allowed_host or host != allowed_host.strip().lower() or allowed_host != allowed_host.strip():
        raise GuardError(
            "the Access service token is only sent to the approved host; "
            "DEMO_URL does not match CF_ACCESS_ALLOWED_HOST"
        )
    target = f"https://{host}/{VERSION_FILE}"
    headers = {"CF-Access-Client-Id": client_id, "CF-Access-Client-Secret": client_secret}
    detail = "no attempt made"
    for attempt in range(attempts):
        if attempt:
            sleep(delay)
        try:
            status, _, body = fetch(target, headers)
        except (urllib.error.URLError, OSError) as error:
            detail = f"request failed: {type(error).__name__}"
            continue
        if status != 200:
            detail = f"HTTP {status} (is the service token allowed by an Access policy?)"
            continue
        try:
            served = json.loads(body.decode("utf-8")).get("sha")
        except (ValueError, AttributeError):
            detail = f"{VERSION_FILE} is not the expected JSON"
            continue
        if served == sha:
            return
        detail = f"site serves {served}, expected {sha}"
    raise GuardError(f"content check failed on {target}: {detail}")


def deployment_url(log_text: str, demo_url: str) -> str:
    """Pick the per-deployment *.pages.dev URL out of wrangler's output."""
    production = demo_host(demo_url)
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
        raise GuardError(f"expected exactly one deployment URL in the wrangler output, found {len(urls)}")
    return urls[0]


# ---------------------------------------------------------------------- CLI


def cmd_gate(args) -> None:
    status, reasons = gate(dict(os.environ), Path(args.app))
    emit_output(status=status)
    if status == "waiting":
        lines = "\n".join(f"- {reason}" for reason in reasons)
        print("Waiting, nothing is deployed:\n" + lines)
        summarize("### Demo deploy: waiting\n\nNothing was deployed.\n\n" + lines)
    else:
        summarize("### Demo deploy: configuration ready")


def cmd_verify_merge(args) -> None:
    pulls = json.loads(Path(args.pulls).read_text(encoding="utf-8"))
    pull = select_merged_pull(pulls, args.sha, args.base)
    head = pull.get("head", {}).get("sha", "")
    if args.checks is None:
        emit_output(pr=pull["number"], head_sha=head)
        return
    data = json.loads(Path(args.checks).read_text(encoding="utf-8"))
    required = required_check(os.environ)
    passed = verify_checks(data.get("check_runs", []), required, total=data.get("total_count"))
    issues = referenced_issues(f"{pull.get('title', '')}\n{pull.get('body') or ''}")
    issue_text = ", ".join(f"#{n}" for n in issues) or "(no issue reference in the PR)"
    emit_output(pr=pull["number"], issues=" ".join(f"#{n}" for n in issues))
    summarize(
        "### Trace\n\n"
        "| Item | Value |\n|---|---|\n"
        f"| Issue | {issue_text} |\n"
        f"| Pull request | #{pull['number']} |\n"
        f"| PR head checked | `{head}` |\n"
        f"| Required check passed | {', '.join(passed)} |\n"
        f"| Deployed commit | `{args.sha}` |"
    )


def cmd_stage(args) -> None:
    dest = Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)
    files = stage(Path(args.src), dest, args.sha)
    print(f"staged {len(files)} files from {args.src}")
    summarize(f"Staged {len(files)} static files from `{args.src}/` only.")


def cmd_probe(args) -> None:
    probe_protected(args.url, args.team_domain, args.attempts, args.delay)
    print(f"protected: {args.url}")
    summarize(f"- `{args.label}`: {args.url} requires team login (Cloudflare Access)")


def cmd_probe_content(args) -> None:
    client_id = os.environ.get("CF_ACCESS_CLIENT_ID", "")
    client_secret = os.environ.get("CF_ACCESS_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        print("content check skipped: no Access service token configured")
        summarize("- content check: **not verified** (no service token); confirm in a browser")
        emit_output(content="unverified")
        return
    probe_content(args.url, args.sha, client_id, client_secret,
                  os.environ.get("CF_ACCESS_ALLOWED_HOST", ""), args.attempts, args.delay)
    print("content check passed")
    summarize(f"- content check: {args.url} serves `{args.sha}`")
    emit_output(content="verified")


def cmd_deployment_url(args) -> None:
    text = Path(args.log).read_text(encoding="utf-8", errors="replace")
    emit_output(url=deployment_url(text, args.demo_url))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("gate")
    p.add_argument("--app", default="app")
    p.set_defaults(func=cmd_gate)

    p = sub.add_parser("verify-merge")
    p.add_argument("--sha", required=True)
    p.add_argument("--pulls", required=True)
    p.add_argument("--checks")
    p.add_argument("--base", default="main")
    p.set_defaults(func=cmd_verify_merge)

    p = sub.add_parser("stage")
    p.add_argument("--src", default="app")
    p.add_argument("--dest", required=True)
    p.add_argument("--sha", required=True)
    p.set_defaults(func=cmd_stage)

    p = sub.add_parser("probe")
    p.add_argument("--url", required=True)
    p.add_argument("--team-domain", required=True)
    p.add_argument("--label", default="probe")
    p.add_argument("--attempts", type=int, default=1)
    p.add_argument("--delay", type=float, default=5.0)
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("probe-content")
    p.add_argument("--url", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--attempts", type=int, default=6)
    p.add_argument("--delay", type=float, default=10.0)
    p.set_defaults(func=cmd_probe_content)

    p = sub.add_parser("deployment-url")
    p.add_argument("--log", required=True)
    p.add_argument("--demo-url", required=True)
    p.set_defaults(func=cmd_deployment_url)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except GuardError as error:
        print("::error::" + str(error).replace("%", "%25").replace("\r", "").replace("\n", "%0A"))
        print(str(error), file=sys.stderr)
        summarize(f"### Demo deploy stopped\n\n```\n{error}\n```")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
