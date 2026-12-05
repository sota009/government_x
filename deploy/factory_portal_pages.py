#!/usr/bin/env python3
"""Guards for the factory portal's own Cloudflare Pages deployment (dev -> production).

Standard library only. Called from .github/workflows/factory-portal.yml and
runnable locally. The portal (form at /, monitoring at /dashboard/) is built by
`python3 -m factory_portal build --out DIR`. It is not the generated
application: it has its own workflow, its own two GitHub Environments and its
own two Pages projects, and it never reads or writes anything of the
application release (deploy/release.py), whose helpers it only imports.

Subcommands
  plan       decide the mode: waiting / skipped / deploy
  settings   check one Environment: waiting / ready (and what it serves now)
  build      build the portal once, check that it is the form and the
             monitoring page with every file they load, add the version file
  deploy     upload the built site to one Environment (unless it already
             serves exactly this build) and compare every file it serves
             with the built bytes; production needs the verdict of dev
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release  # noqa: E402  (deploy/release.py: shared guards, pinned wrangler)
from release import GuardError  # noqa: E402

DEV, PRODUCTION = "factory-dev", "factory-production"
# The only Pages project each Environment may name. Another name (above all a
# project of the application) is refused; changing one is a reviewed code change.
EXPECTED_PROJECT = {DEV: "government-x-factory-dev", PRODUCTION: "government-x-factory-prod"}
PROJECT_VAR, URL_VAR = "FACTORY_PAGES_PROJECT", "FACTORY_PAGES_URL"
SHARED_VARS = release.SHARED_VARS
SECRETS = ("CLOUDFLARE_API_TOKEN", "CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET")
# Settings of the application release. Read only to refuse a collision.
APP_PROJECT_VARS = ("DEV_PAGES_PROJECT", "PROD_PAGES_PROJECT")
APP_URL_VARS = ("DEV_URL", "PROD_URL")

BUILDER = "factory_portal"
# The official entrance the form sends to (factory_portal.build.ISSUE_TEMPLATE_PATH). Until it is
# on main nothing is built, and the build itself is run with --require-issue-form.
ISSUE_FORM = ".github/ISSUE_TEMPLATE/app-request.yml"
BUILD_TIMEOUT = 300
VERSION_FILE = "factory-portal-version.json"
# The two pages the portal exists for: site path -> built file.
PAGES = {"/": "index.html", "/dashboard/": "dashboard/index.html"}
NOT_FOUND_PAGE = "404.html"
FORBIDDEN_NAMES = release.FORBIDDEN_NAMES | {VERSION_FILE, "functions"}
MAX_FILES = 500
MAX_FILE_BYTES = release.MAX_BODY_BYTES  # every file is read back and compared
MAX_REDIRECTS = 2
# Elements whose file the page cannot work without.
ASSET_ATTRIBUTES = {"script": "src", "link": "href", "img": "src", "source": "src", "iframe": "src"}


# ------------------------------------------------------------ configuration


def check_shared(env: Mapping[str, str]) -> None:
    if not release.ACCOUNT_ID.match(env.get("CLOUDFLARE_ACCOUNT_ID", "")):
        raise GuardError("CLOUDFLARE_ACCOUNT_ID must be the 32-character hex account id")
    if not release.TEAM_DOMAIN.match(env.get("CF_ACCESS_TEAM_DOMAIN", "")):
        raise GuardError("CF_ACCESS_TEAM_DOMAIN must look like <team>.cloudflareaccess.com")


def same_site(a: str, b: str) -> bool:
    """x.pages.dev and <alias>.x.pages.dev are one Pages project."""
    return a == b or (b.endswith(".pages.dev") and a.endswith("." + b)) or (
        a.endswith(".pages.dev") and b.endswith("." + a))


def missing_settings(env: Mapping[str, str]) -> list[str]:
    return [var for var in (PROJECT_VAR, URL_VAR) if not env.get(var, "").strip()]


def load_target(env: Mapping[str, str], name: str, peer_url: str = "") -> release.Target:
    """The Pages project and URL of one Environment, or GuardError.

    There is no default and no fallback: the project must be the one name
    reserved for this Environment and the URL must be that project's own
    https://<project>.pages.dev. Custom hosts are not supported. Neither may
    belong to the application release or to the other portal Environment.
    Every request that carries a service token is built from this Target, so
    no token is ever sent to a host that failed these checks.
    """
    if name not in EXPECTED_PROJECT:
        raise GuardError(f"unknown environment: {name}")
    check_shared(env)
    project, url = env.get(PROJECT_VAR, ""), env.get(URL_VAR, "")
    app_projects = {env.get(var, "") for var in APP_PROJECT_VARS} - {""}
    if project in app_projects or EXPECTED_PROJECT[name] in app_projects:
        raise GuardError(f"{PROJECT_VAR} of {name} is a Pages project of the application release "
                         f"({' / '.join(APP_PROJECT_VARS)}); the portal needs its own project")
    if project != EXPECTED_PROJECT[name]:
        raise GuardError(f"{PROJECT_VAR} of {name} must be '{EXPECTED_PROJECT[name]}', not '{project[:60]}'")
    try:
        host = release.site_host(url)
    except GuardError as error:
        raise GuardError(f"{URL_VAR} of {name}: {error}") from None
    if host != f"{project}.pages.dev":
        raise GuardError(f"{URL_VAR} of {name} must be https://{project}.pages.dev "
                         "(the normal host of the Pages project), not another host")
    for var in APP_URL_VARS:
        other = urllib.parse.urlsplit(env.get(var, "")).hostname
        if other and same_site(host, other.lower()):
            raise GuardError(f"{URL_VAR} of {name} is the application's site ({var}); the portal needs its own")
    if peer_url:
        peer = next(other for other in EXPECTED_PROJECT if other != name)
        if release.site_host(peer_url) != f"{EXPECTED_PROJECT[peer]}.pages.dev":
            raise GuardError(f"the URL of {peer} must be https://{EXPECTED_PROJECT[peer]}.pages.dev")
    return release.Target(name, project, url)


def access_token(env: Mapping[str, str], name: str) -> release.AccessToken:
    missing = [secret for secret in SECRETS if not env.get(secret)]
    if missing:
        raise GuardError(f"secrets not set on the {name} environment: " + ", ".join(missing))
    token = release.AccessToken.from_env(env)
    if token is None:  # unreachable after the check above; narrows the type
        raise GuardError(f"the Access service token of {name} is required")
    return token


def check_event(event: str) -> None:
    if event not in (*release.AUTOMATIC_EVENTS, "workflow_dispatch"):
        raise GuardError(f"unsupported event: {event}")


def idle(event: str, reasons: list[str]) -> tuple[str, list[str]]:
    """Not set up yet: automatic runs wait quietly, a run started by a person fails."""
    if event in release.AUTOMATIC_EVENTS:
        return "waiting", reasons
    raise GuardError("a portal deployment was requested but is not possible yet: " + "; ".join(reasons))


def plan(env: Mapping[str, str], event: str, root: Path, repo: Any) -> tuple[str, list[str]]:
    """Return (mode, reasons). mode is 'waiting', 'skipped' or 'deploy'.

    Only the head of main, with the required CI check green, is ever built.
    """
    check_event(event)
    if event == "workflow_run" and (problem := release.trigger_problem(env)):
        return "skipped", [problem]
    reasons = []
    if not (root / BUILDER / "__main__.py").is_file():
        reasons.append(f"{BUILDER}/ (python3 -m {BUILDER} build) does not exist on main yet")
    if not (root / ISSUE_FORM).is_file():
        reasons.append(f"{ISSUE_FORM} (the issue form the portal sends to) does not exist on main yet")
    missing = [var for var in SHARED_VARS if not env.get(var, "").strip()]
    if missing:
        reasons.append("repository variables not set: " + ", ".join(missing))
    if reasons:
        return idle(event, reasons)
    check_shared(env)
    sha = env.get("SHA", "")
    if not release.SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    head = str((repo.api("branches/main").get("commit") or {}).get("sha", ""))
    if head != sha:
        return "skipped", [f"superseded: main is now at {head[:12]}, which gets its own run"]
    try:
        release.ci_passed(repo, sha, release.required_check(env))
    except GuardError as error:
        if event == "workflow_dispatch":
            raise
        return "skipped", [f"not deployed until CI has succeeded on main: {error}"]
    return "deploy", []


def settings(env: Mapping[str, str], name: str, event: str, fetch: release.Fetch = release.http_get) -> dict:
    """One Environment before anything is built: 'waiting' or 'ready', never a write."""
    check_event(event)
    if name not in EXPECTED_PROJECT:
        raise GuardError(f"unknown environment: {name}")
    missing = missing_settings(env)
    if missing:
        state, reasons = idle(event, [f"variables not set on the {name} environment: " + ", ".join(missing)])
        return {"state": state, "reasons": reasons, "url": "", "sha": "", "build": ""}
    target = load_target(env, name)
    token = access_token(env, name)
    served, _ = served_version(target, token, fetch)
    return {"state": "ready", "reasons": [], "url": target.url, **(served or {"sha": "", "build": ""})}


# ----------------------------------------------------------------- building


def page_path(rel: str) -> str:
    """The site path of a built file ('dashboard/index.html' -> '/dashboard/')."""
    if rel == "index.html":
        return "/"
    return "/" + (rel[: -len("index.html")] if rel.endswith("/index.html") else rel)


def check_tree(site: Path, stamped: bool = False) -> list[str]:
    """Relative files of the built portal, or GuardError. Plain static files only.

    stamped: the version file this module adds is present and is not listed.
    """
    if site.is_symlink() or not site.is_dir():
        raise GuardError(f"{site} must be a real directory")
    files, problems = [], []
    for root, dirs, names in os.walk(site, followlinks=False):
        for name in sorted(dirs + names):
            path = Path(root) / name
            rel = path.relative_to(site).as_posix()
            if stamped and rel == VERSION_FILE and path.is_file() and not path.is_symlink():
                continue
            if path.is_symlink():
                problems.append(f"{rel}: symlinks are not allowed")
            elif name.startswith(".") or name.lower() in FORBIDDEN_NAMES:
                problems.append(f"{rel}: dotfile, Pages control file or reserved name")
            elif not release.CHECK_PATH.match("/" + rel) or ".." in rel:
                problems.append(f"{rel}: name must use only A-Z a-z 0-9 . _ ~ -")
            elif path.is_dir():
                continue
            elif not path.is_file():
                problems.append(f"{rel}: not a regular file")
            elif path.stat().st_size > MAX_FILE_BYTES:
                problems.append(f"{rel}: larger than {MAX_FILE_BYTES} bytes")
            else:
                files.append(rel)
        dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink()]
    problems += [f"{rel}: missing (the page {path} is required)" for path, rel in PAGES.items() if rel not in files]
    if len(files) > MAX_FILES:
        problems.append(f"more than {MAX_FILES} files")
    if problems:
        raise GuardError("the built portal is not deployable:\n  " + "\n  ".join(sorted(problems)))
    return sorted(files)


def build_digest(site: Path, files: list[str]) -> str:
    """sha256 over the name and content of every file the portal's build wrote."""
    digest = hashlib.sha256()
    for rel in sorted(files):
        name = rel.encode("utf-8")
        digest.update(len(name).to_bytes(4, "big") + name)
        digest.update(hashlib.sha256((site / rel).read_bytes()).digest())
    return digest.hexdigest()


class _Assets(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        wanted = ASSET_ATTRIBUTES.get(tag)
        self.found += [value for key, value in attrs if key == wanted and value]


def missing_assets(site: Path, files: list[str]) -> list[str]:
    """Scripts, styles, images and frames a page loads from this site but the build lacks."""
    known, problems = set(files), []
    for rel in files:
        if not rel.endswith(".html"):
            continue
        parser = _Assets()
        parser.feed((site / rel).read_text(encoding="utf-8", errors="replace"))
        for reference in parser.found:
            link = urllib.parse.urlsplit(urllib.parse.urljoin("https://portal.invalid" + page_path(rel), reference))
            if link.scheme != "https" or link.hostname != "portal.invalid":
                continue  # another origin or data:, never requested by the verification
            path = urllib.parse.unquote(link.path).lstrip("/")
            wanted = [path + "index.html"] if path == "" or path.endswith("/") else [path, path + ".html"]
            if not known.intersection(wanted):
                problems.append(f"{rel}: loads {reference[:120]}, which is not in the build")
    return problems


class _Form(HTMLParser):
    """What makes / the request form, read from its elements (never from its wording)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        kind = (given.get("type") or "").lower()
        if tag == "form":
            self.found.add("form")
        elif tag == "textarea" and not {"hidden", "readonly", "disabled"} & set(given):
            self.found.add("textarea")
        elif "disabled" not in given and ((tag == "button" and kind in ("", "submit"))
                                          or (tag == "input" and kind == "submit")):
            self.found.add("submit")
        elif tag == "a" and given.get("href"):
            link = urllib.parse.urlsplit(urllib.parse.urljoin("https://portal.invalid/", given["href"] or ""))
            if link.hostname == "portal.invalid" and link.path in ("/dashboard/", "/dashboard/index.html"):
                self.found.add("dashboard")


FORM_PARTS = {"form": "<form>", "textarea": "<textarea> the visitor can type into",
              "submit": "submit button", "dashboard": "link to /dashboard/"}


def missing_form_parts(site: Path) -> list[str]:
    parser = _Form()
    parser.feed((site / PAGES["/"]).read_text(encoding="utf-8", errors="replace"))
    return [f"{PAGES['/']}: the form page has no {text}" for part, text in FORM_PARTS.items()
            if part not in parser.found]


def run_builder(root: Path, dest: Path) -> None:
    """The portal's own build, without any credential in its environment."""
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL") if key in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.run([sys.executable, "-m", BUILDER, "build", "--out", str(dest), "--require-issue-form"],
                              cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              timeout=BUILD_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise GuardError(f"python3 -m {BUILDER} build did not finish in {BUILD_TIMEOUT}s") from None
    print(proc.stdout)
    if proc.returncode != 0:
        raise GuardError(f"python3 -m {BUILDER} build failed (exit {proc.returncode}): {proc.stdout.strip()[-500:]}")


def build_site(root: Path, dest: Path, sha: str, builder: Any = run_builder) -> dict:
    """Build into the empty directory dest and stamp it. Returns sha, build, digest, files.

    'build' is the digest of what the portal's build wrote; 'digest' also
    covers the version file and identifies the artifact every job must hold.
    """
    if not release.SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise GuardError(f"{dest} must be empty")
    dest.mkdir(parents=True, exist_ok=True)
    builder(root, dest)
    files = check_tree(dest)
    problems = missing_assets(dest, files) + missing_form_parts(dest)
    if problems:
        raise GuardError("the built portal is not deployable:\n  " + "\n  ".join(problems))
    build = build_digest(dest, files)
    (dest / VERSION_FILE).write_text(json.dumps({"sha": sha, "build": build}) + "\n", encoding="utf-8")
    return {"sha": sha, "build": build, "digest": release.tree_digest(dest), "files": len(files)}


def read_site(site: Path, sha: str, digest: str) -> tuple[str, list[str]]:
    """(build, files) of the artifact, only if it is exactly the one built for sha."""
    if release.tree_digest(site) != digest:
        raise GuardError("the site to deploy is not the built artifact (digest mismatch)")
    try:
        stamp = json.loads((site / VERSION_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stamp = None
    if not isinstance(stamp, dict) or stamp.get("sha") != sha or not isinstance(stamp.get("build"), str):
        raise GuardError("the artifact was built for a different commit")
    files = check_tree(site, stamped=True)
    if build_digest(site, files) != stamp["build"]:
        raise GuardError("the artifact does not match its own version file")
    return stamp["build"], files


# ------------------------------------------------------------------ probing


def served_version(target: release.Target, token: release.AccessToken,
                   fetch: release.Fetch = release.http_get) -> tuple[dict | None, str]:
    """({'sha', 'build'} the site serves, detail)."""
    try:
        status, _, body = release.site_get(target, "/" + VERSION_FILE, token, fetch)
    except (urllib.error.URLError, OSError) as error:
        return None, f"request failed: {type(error).__name__}"
    if status != 200:
        return None, f"HTTP {status} (no portal deployed yet, or the service token is not allowed by Access)"
    try:
        stamp = json.loads(body.decode("utf-8"))
        version = {"sha": stamp["sha"], "build": stamp["build"]}
    except (ValueError, KeyError, TypeError):
        return None, f"{VERSION_FILE} is not the expected JSON"
    if not all(isinstance(value, str) for value in version.values()):
        return None, f"{VERSION_FILE} is not the expected JSON"
    return version, f"serves {version['sha'][:12]} build {version['build'][:12]}"


def wait_for_version(target: release.Target, version: Mapping[str, str], token: release.AccessToken,
                     fetch: release.Fetch, sleep: release.Sleep, attempts: int = 6, delay: float = 10.0) -> None:
    detail = "no attempt made"
    for attempt in range(attempts):
        if attempt:
            sleep(delay)
        served, detail = served_version(target, token, fetch)
        if served == version:
            return
    raise GuardError(f"{target.name} does not serve {version['sha'][:12]} build {version['build'][:12]}: {detail}")


def get_file(target: release.Target, path: str, token: release.AccessToken, fetch: release.Fetch,
             redirects: int = MAX_REDIRECTS) -> tuple[int, bytes, str]:
    """(status, body, final path). Follows only redirects that stay on the target's own host.

    Pages answers /a/index.html and /a.html with a redirect to /a/ and /a. The
    service token is sent by release.site_get alone, which builds every URL
    from the target's host; a redirect to any other host ends the request.
    """
    for _ in range(redirects + 1):
        status, location, body = release.site_get(target, path, token, fetch)
        if status not in (301, 302, 303, 307, 308):
            return status, body, path
        link = urllib.parse.urlsplit(location)
        if link.netloc and (link.scheme != "https" or link.hostname != target.host or link.port):
            return status, b"", f"{path} -> another host"
        if link.query or not link.path.startswith("/"):
            return status, b"", f"{path} -> {location[:80]}"
        path = link.path
    return status, b"", f"{path} (too many redirects)"


def check_file(target: release.Target, site: Path, rel: str, path: str, token: release.AccessToken,
               fetch: release.Fetch, direct: bool = False) -> str:
    """'' if the site serves exactly the built bytes of rel at path, else why not."""
    allowed = (200, 404) if rel == NOT_FOUND_PAGE else (200,)
    try:
        status, body, final = get_file(target, path, token, fetch, redirects=0 if direct else MAX_REDIRECTS)
    except (urllib.error.URLError, OSError) as error:
        return f"request failed: {type(error).__name__}"
    if status not in allowed:
        return f"HTTP {status} at {final}"
    if hashlib.sha256(body).digest() != hashlib.sha256((site / rel).read_bytes()).digest():
        return f"content at {final} differs from the built file"
    return ""


def verify_served(target: release.Target, site: Path, files: list[str], version: Mapping[str, str],
                  token: release.AccessToken, fetch: release.Fetch = release.http_get,
                  sleep: release.Sleep = time.sleep, attempts: int = 3, delay: float = 5.0) -> list[dict]:
    """Failures ([] if none): the two pages and every built file, byte for byte.

    The served version must be this build before and after the comparison, so
    the result cannot describe a mixture of two deployments.
    """
    wait_for_version(target, version, token, fetch, sleep)
    wanted = [(path, rel, True) for path, rel in PAGES.items()] + [("/" + rel, rel, False) for rel in files]
    failures = []
    for path, rel, direct in wanted:
        detail = "no attempt made"
        for attempt in range(attempts):
            if attempt:
                sleep(delay)
            detail = check_file(target, site, rel, path, token, fetch, direct)
            if not detail:
                break
        if detail:
            failures.append({"path": path, "file": rel, "detail": detail})
    served, detail = served_version(target, token, fetch)
    if served != version:
        failures.append({"path": "/" + VERSION_FILE, "file": VERSION_FILE,
                         "detail": f"{target.name} changed during the verification ({detail})"})
    return failures


# ---------------------------------------------------------------- deploying


def authorize_production(verdict: Any, sha: str, digest: str, build: str, files: int, dev_url: str) -> None:
    """Production is only reachable with dev's verdict for exactly these bytes."""
    if not isinstance(verdict, Mapping) or verdict.get("version") != 1 or verdict.get("environment") != DEV:
        raise GuardError(f"production needs the verdict of the {DEV} verification")
    if verdict.get("verified") is not True or verdict.get("failures") != []:
        raise GuardError(f"the {DEV} verification did not succeed")
    if (verdict.get("sha"), verdict.get("digest"), verdict.get("build")) != (sha, digest, build):
        raise GuardError("the verdict is for a different commit or artifact")
    if verdict.get("files") != files or verdict.get("pages") != sorted(PAGES):
        raise GuardError("the verdict does not cover every page and file of the artifact")
    if not dev_url or verdict.get("url") != dev_url:
        raise GuardError(f"the verdict was not produced on the {DEV} environment")


def deploy(env: Mapping[str, str], name: str, site: Path, sha: str, digest: str, peer_url: str,
           verdict: Any = None, wrangler: release.Wrangler = release.run_wrangler,
           fetch: release.Fetch = release.http_get, sleep: release.Sleep = time.sleep) -> dict:
    """Make one Environment serve the artifact and prove it. Returns the verdict (never raises on a mismatch).

    Everything that could be wrong with the settings or the artifact raises
    before the first request that changes anything. An Environment that
    already serves exactly this build is not uploaded to again.
    """
    if not release.SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    missing = missing_settings(env)
    if missing:
        raise GuardError(f"variables not set on the {name} environment: " + ", ".join(missing))
    if not peer_url:
        raise GuardError(f"the URL of the other portal environment is required ({DEV} and {PRODUCTION} are a pair)")
    target = load_target(env, name, peer_url)
    token = access_token(env, name)
    build, files = read_site(site, sha, digest)
    if name == PRODUCTION:
        authorize_production(verdict, sha, digest, build, len(files), peer_url)
    team = env["CF_ACCESS_TEAM_DOMAIN"]
    version = {"sha": sha, "build": build}
    release.probe_protected(target.url, team, attempts=3, fetch=fetch, sleep=sleep)

    result: dict[str, Any] = {"version": 1, "environment": name, "project": target.project, "url": target.url,
                              "sha": sha, "digest": digest, "build": build, "files": len(files),
                              "pages": sorted(PAGES), "uploaded": False, "deployment_url": "",
                              "verified": False, "failures": []}
    served, _ = served_version(target, token, fetch)
    if served != version:
        log = wrangler(target, site, sha, env)
        result.update(uploaded=True, deployment_url=release.deployment_url(log, target.url))
        release.probe_protected(target.url, team, attempts=6, delay=10, fetch=fetch, sleep=sleep)
        release.probe_protected(result["deployment_url"], team, attempts=6, delay=10, fetch=fetch, sleep=sleep)
    try:
        result["failures"] = verify_served(target, site, files, version, token, fetch, sleep)
    except GuardError as error:
        result["failures"] = [{"path": "/" + VERSION_FILE, "file": VERSION_FILE, "detail": str(error)}]
    result["verified"] = not result["failures"]
    return result


# ---------------------------------------------------------------------- CLI


def report_idle(what: str, mode: str, reasons: list[str]) -> None:
    lines = "\n".join(f"- {reason}" for reason in reasons)
    print(f"{mode}, nothing is deployed:\n{lines}")
    release.summarize(f"### Factory portal {what}: {mode}\n\nNothing was deployed.\n\n{lines}")


def cmd_plan(args: argparse.Namespace) -> None:
    mode, reasons = plan(os.environ, args.event, Path.cwd(), release.Repo(os.environ.get("REPO", ""), Path.cwd()))
    release.emit_output(mode=mode)
    if reasons:
        report_idle("plan", mode, reasons)


def cmd_settings(args: argparse.Namespace) -> None:
    result = settings(os.environ, args.env, args.event)
    release.emit_output(state=result["state"], url=result["url"], served_sha=result["sha"],
                        served_build=result["build"])
    if result["reasons"]:
        report_idle(f"settings of `{args.env}`", result["state"], result["reasons"])


def cmd_build(args: argparse.Namespace) -> None:
    info = build_site(Path.cwd(), Path(args.out), args.sha)
    current = (args.production_sha, args.production_build) == (info["sha"], info["build"])
    release.emit_output(digest=info["digest"], build=info["build"], current="true" if current else "false")
    release.summarize(
        f"### Factory portal built from `{args.sha}`\n\n{info['files']} files, build `{info['build']}`, "
        f"artifact `{info['digest']}`."
        + (f"\n\n`{PRODUCTION}` already serves exactly this build. Nothing is deployed." if current else ""))


def cmd_deploy(args: argparse.Namespace) -> None:
    verdict = None
    if args.verdict:
        try:
            verdict = json.loads(Path(args.verdict).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise GuardError(f"cannot read {args.verdict}") from None
    result = deploy(os.environ, args.env, Path(args.site), args.sha, args.digest, args.peer_url, verdict)
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    release.emit_output(url=result["url"])
    rows = "\n".join(f"| `{release.cell(item['path'])}` | {release.cell(item['detail'])} |"
                     for item in result["failures"])
    release.summarize(
        f"### Factory portal on `{args.env}`: {'verified' if result['verified'] else 'NOT verified'}\n\n"
        "| Item | Value |\n|---|---|\n"
        f"| Commit | `{result['sha']}` |\n"
        f"| Build / artifact | `{result['build']}` / `{result['digest']}` |\n"
        f"| Pages project | `{result['project']}` |\n"
        f"| Form (team login required) | {result['url']}/ |\n"
        f"| Monitoring | {result['url']}/dashboard/ |\n"
        f"| Upload | {result['deployment_url'] or 'not needed: this build was already served'} |\n"
        f"| Compared with the built bytes | {len(PAGES)} pages, {result['files']} files |"
        + (f"\n\n| Path | Problem |\n|---|---|\n{rows}" if rows else ""))
    if not result["verified"]:
        raise GuardError(f"{args.env} does not serve the built portal: "
                         + "; ".join(f"{item['path']}: {item['detail']}" for item in result["failures"][:5]))
    release.emit_output(verified="true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    environments = (DEV, PRODUCTION)

    p = sub.add_parser("plan")
    p.add_argument("--event", required=True)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("settings")
    p.add_argument("--env", required=True, choices=environments)
    p.add_argument("--event", required=True)
    p.set_defaults(func=cmd_settings)

    p = sub.add_parser("build")
    p.add_argument("--sha", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--production-sha", default="")
    p.add_argument("--production-build", default="")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("deploy")
    p.add_argument("--env", required=True, choices=environments)
    p.add_argument("--site", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--peer-url", required=True)
    p.add_argument("--verdict")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_deploy)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except GuardError as error:
        print("::error::" + str(error).replace("%", "%25").replace("\r", "").replace("\n", "%0A"))
        print(str(error), file=sys.stderr)
        release.summarize(f"### Factory portal stopped\n\n```\n{error}\n```")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
