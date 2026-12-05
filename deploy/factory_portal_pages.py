#!/usr/bin/env python3
"""Guards for the factory portal's own Cloudflare Pages deployment (preview -> production).

Standard library only. Called from .github/workflows/factory-portal.yml and
runnable locally. The portal (form at /, the factory monitor with the data of
real requests at /dashboard/, recorded demo at /demo/) is built by
`python3 -m factory_portal build --out DIR`. It is not the generated
application and never reads or writes anything of the application release
(deploy/release.py), whose helpers it only imports.

Everything happens in the one Pages project the public site has always been
served from, https://clearpath-factory.pages.dev, with the upload token the
repository already holds for it. Nothing is created or configured. The built
artifact first goes to a preview branch of that project, is read back at the
preview's own address without any credential, and only then is the same
artifact uploaded to the production branch. This module is the site's only
writer.

Subcommands
  plan       decide the mode: waiting / skipped / deploy
  build      build the portal once, check that it is the form, the factory
             monitor wired to real data and the recorded demo with every
             file they load, read that real data, add the version file;
             waiting while /dashboard/ is not that monitor or has no data
  upload     the only step that holds the upload token: check that the
             project's production branch is main, then upload the artifact
             to the preview branch, or (with the preview's verdict) to main
  verify     without the token: read the real data, then compare every file
             and shared address the preview or the public site serves with
             the built bytes
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release  # noqa: E402  (deploy/release.py: shared guards, pinned wrangler)
from release import GuardError  # noqa: E402

# The one Pages project of the portal and its public address. Fixed here: no
# variable can point the upload anywhere else, and changing it is a reviewed
# code change.
PROJECT = "clearpath-factory"
SITE_URL = f"https://{PROJECT}.pages.dev"
# The branch whose uploads the public address serves, and the branch the
# candidate is uploaded to first. An upload to PREVIEW_BRANCH is a preview only
# while the project's production branch is PRODUCTION_BRANCH, so that is read
# from Cloudflare before every upload.
PRODUCTION_BRANCH, PREVIEW_BRANCH = "main", "candidate"
PREVIEW, PRODUCTION = "preview", "production"
# Every upload of the project gets an address of its own that never changes.
PREVIEW_HOST = re.compile(rf"^[0-9a-f]{{8}}\.{re.escape(PROJECT)}\.pages\.dev$")
# The credentials the repository already has for this project: the account id
# (repository variable) and the upload token of the GitHub Environment below,
# which the jobs read without creating a deployment record.
ENVIRONMENT = "production"
ACCOUNT_VAR, DEPLOY_SECRET = "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"
SHARED_VARS = (ACCOUNT_VAR,)
UPLOAD_ADDRESS = re.compile(rf"https://[0-9a-f]{{8}}\.{re.escape(PROJECT)}\.pages\.dev(?![A-Za-z0-9.:@-])")
API = "https://api.cloudflare.com/client/v4"
# Settings of the application release. Read only to refuse a collision.
APP_PROJECT_VARS = ("DEV_PAGES_PROJECT", "PROD_PAGES_PROJECT")
APP_URL_VARS = ("DEV_URL", "PROD_URL")

BUILDER = "factory_portal"
# The official entrance the form sends to (factory_portal.build.ISSUE_TEMPLATE_PATH). Until it is
# on main nothing is built, and the build itself is run with --require-issue-form.
ISSUE_FORM = ".github/ISSUE_TEMPLATE/app-request.yml"
BUILD_TIMEOUT = 300
VERSION_FILE = "factory-portal-version.json"
# The pages the portal exists for: site path -> built file.
LIVE_PAGE, DEMO_PAGE = "/dashboard/", "/demo/"
PAGES = {"/": "index.html", LIVE_PAGE: "dashboard/index.html", DEMO_PAGE: "demo/index.html"}
# What makes /dashboard/ the factory monitor with the data of real requests,
# read from its elements and never from its wording:
#   - the parts of the monitor people already use: the sidebar, the stages,
#     the inspection panel and the list a Run is selected from (SHELL_IDS);
#   - <meta name="factory-dashboard-source" content="live">, which no page
#     under /demo/ may carry;
#   - the script that reads the real data (LIVE_SCRIPT);
#   - it is not one of the recorded pages kept under /demo/.
SHELL_IDS = ("appRail", "factoryStages", "gateList", "runList")
SOURCE_META, LIVE = "factory-dashboard-source", "live"
LIVE_SCRIPT = "static/dashboard.js"
LIVE_SOURCE = "factory_portal/static/dashboard.js"
# Where the monitor reads the real data from: the public snapshots named in
# the built static/config.js (factory_portal/README.md). Only this host, only
# the repository's own path, never with a credential.
CONFIG_FILE, CONFIG_PREFIX = "static/config.js", "window.FACTORY_PORTAL_CONFIG = "
DATA_HOST = "raw.githubusercontent.com"
DATA_PATH = re.compile(r"^/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/$")
DATA_INDEX = "index.json"
# The addresses people already open and share: (path, query). Each must end on
# the site's own host at the built /dashboard/ page with the query unchanged.
# The site is static, so the issue number is only an example of one.
ROUTES = (("/dashboard", ""), ("/dashboard", "issue=68"), (LIVE_PAGE, "issue=68"))
QUERY = re.compile(r"^(?:[a-z]{1,20}=[0-9]{1,9})?$")
REDIRECTS = (301, 302, 303, 307, 308)
# Never published, whatever the build copied: credentials and their names.
EXPOSED = re.compile(rb"BEGIN [A-Z ]{0,20}PRIVATE KEY|CLOUDFLARE_API_TOKEN|CF_ACCESS_CLIENT_SECRET"
                     rb"|gh[opusr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{20}")
NOT_FOUND_PAGE = "404.html"
FORBIDDEN_NAMES = release.FORBIDDEN_NAMES | {VERSION_FILE, "functions"}
MAX_FILES = 500
MAX_FILE_BYTES = release.MAX_BODY_BYTES  # every file is read back and compared
MAX_REDIRECTS = 2
# Elements whose file the page cannot work without.
ASSET_ATTRIBUTES = {"script": "src", "link": "href", "img": "src", "source": "src", "iframe": "src"}


# ------------------------------------------------------------ configuration


def same_site(a: str, b: str) -> bool:
    """x.pages.dev and <alias>.x.pages.dev are one Pages project."""
    return a == b or (b.endswith(".pages.dev") and a.endswith("." + b)) or (
        a.endswith(".pages.dev") and b.endswith("." + a))


def site_target(env: Mapping[str, str]) -> release.Target:
    """The public site, or GuardError. Nothing of it comes from a setting but the account id."""
    if not release.ACCOUNT_ID.match(env.get(ACCOUNT_VAR, "")):
        raise GuardError(f"{ACCOUNT_VAR} must be the 32-character hex account id")
    target = release.Target(PRODUCTION, PROJECT, SITE_URL)
    if PROJECT in {env.get(var, "") for var in APP_PROJECT_VARS}:
        raise GuardError(f"{PROJECT} is a Pages project of the application release "
                         f"({' / '.join(APP_PROJECT_VARS)}); the portal is never uploaded there")
    for var in APP_URL_VARS:
        other = urllib.parse.urlsplit(env.get(var, "")).hostname
        if other and same_site(target.host, other.lower()):
            raise GuardError(f"{SITE_URL} is the application's site ({var}); the portal is never uploaded there")
    return target


def preview_target(url: str) -> release.Target:
    """One upload's own address in the portal's project, or GuardError."""
    try:
        host = release.site_host(url)
    except GuardError as error:
        raise GuardError(f"the preview address is not usable: {error}") from None
    if not PREVIEW_HOST.match(host) or url != f"https://{host}":
        raise GuardError(f"the preview address must be https://<upload id>.{PROJECT}.pages.dev")
    return release.Target(PREVIEW, PROJECT, url)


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
    if not (root / LIVE_SOURCE).is_file():
        reasons.append(f"{LIVE_SOURCE} (it reads the real data for {LIVE_PAGE}) does not exist on main yet; "
                       "the recorded demo is not deployed in its place")
    missing = [var for var in SHARED_VARS if not env.get(var, "").strip()]
    if missing:
        reasons.append("repository variables not set: " + ", ".join(missing))
    if reasons:
        return idle(event, reasons)
    site_target(env)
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


ORIGIN = "https://portal.invalid"  # stands for the site's own origin while addresses are resolved
# Browsers and urllib do not read every address alike ("///host/", "https:///host/", "/\\host/" and
# addresses with tabs lead a browser to another host). Nothing is left to that difference: a <base> may
# only be a plain path, and a reference counts as the site's own only if it has no scheme, does not
# start with two slashes and has no backslash or control character.
ASCII_SPACE = " \t\n\r\f"
BASE_PATH = re.compile(r"^(?!//)[A-Za-z0-9._~/%-]*$")
NOT_OWN = re.compile(r"^(?:[A-Za-z][A-Za-z0-9+.-]*:|[/\\]{2})|[\\\x00-\x1f\x7f]")


class _Based(HTMLParser):
    """Follows <base href> the way a browser does: the first one counts, for what comes after it."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.base: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        if tag == "base" and self.base is None and "href" in given:
            self.base = given["href"] or ""
        else:
            self.element(tag, given)

    def element(self, tag: str, given: dict[str, str | None]) -> None:
        raise NotImplementedError


def base_address(rel: str, base: str | None) -> str:
    """The address the references of the built page rel are resolved against, or GuardError.

    Without <base> that is the page's own address. A <base> must be a plain
    path on the site itself (BASE_PATH): anything else could make the page
    load everything from somewhere that was never compared with the build,
    so it is refused instead of ignored.
    """
    page = ORIGIN + page_path(rel)
    if base is None:
        return page
    path = base.strip(ASCII_SPACE)
    if not BASE_PATH.match(path):
        raise GuardError(f"{rel}: <base href> must be a path on the site itself, not {base[:120]!r}")
    return urllib.parse.urljoin(page, path)


def own_path(rel: str, base: str | None, reference: str) -> str | None:
    """The path on this site a reference of the built page rel leads to; None for another origin or data:."""
    address = base_address(rel, base)
    reference = reference.strip(ASCII_SPACE)
    if NOT_OWN.search(reference):
        return None
    try:
        link = urllib.parse.urlsplit(urllib.parse.urljoin(address, reference))
    except ValueError:
        return None
    if (link.scheme, link.netloc) != tuple(urllib.parse.urlsplit(ORIGIN)[:2]):
        return None
    return urllib.parse.unquote(link.path)


class _Assets(_Based):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[str, str | None]] = []  # (reference, the <base href> in force)

    def element(self, tag: str, given: dict[str, str | None]) -> None:
        reference = given.get(ASSET_ATTRIBUTES.get(tag, ""))
        if reference:
            self.found.append((reference, self.base))


def own_assets(site: Path, rel: str) -> list[tuple[str, str]]:
    """(reference as written, path on this site) of what the built page rel loads from its own site.

    GuardError if the page has a <base href> that leaves the site.
    """
    parser = _Assets()
    parser.feed((site / rel).read_text(encoding="utf-8", errors="replace"))
    base_address(rel, parser.base)
    found = []
    for reference, base in parser.found:
        path = own_path(rel, base, reference)
        if path is not None:
            found.append((reference, path.lstrip("/")))
    return found


def missing_assets(site: Path, files: list[str]) -> list[str]:
    """Scripts, styles, images and frames a page loads from this site but the build lacks."""
    known, problems = set(files), []
    for rel in files:
        if not rel.endswith(".html"):
            continue
        try:
            loaded = own_assets(site, rel)
        except GuardError as error:
            problems.append(str(error))
            continue
        for reference, path in loaded:
            wanted = [path + "index.html"] if path == "" or path.endswith("/") else [path, path + ".html"]
            if not known.intersection(wanted):
                problems.append(f"{rel}: loads {reference[:120]}, which is not in the build")
    return problems


class NotReady(GuardError):
    """The build is sound but /dashboard/ is not the monitor with real data yet: wait, deploy nothing."""


class _Shell(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.source = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        if given.get("id"):
            self.ids.add(given["id"] or "")
        if tag == "meta" and given.get("name") == SOURCE_META:
            self.source = (given.get("content") or "").strip()


def shell_of(site: Path, rel: str) -> _Shell:
    parser = _Shell()
    parser.feed((site / rel).read_text(encoding="utf-8", errors="replace"))
    return parser


def not_live(site: Path, files: list[str]) -> list[str]:
    """Why the built /dashboard/ is not the factory monitor with real data ([] if it is).

    The recorded demo stays reachable under /demo/. It never stands in for
    /dashboard/, and neither does a page without the monitor's own parts: a
    build like that is not deployed anywhere.
    """
    page, recorded = PAGES[LIVE_PAGE], DEMO_PAGE.lstrip("/")
    shell, problems = shell_of(site, page), []
    missing = [f"#{name}" for name in SHELL_IDS if name not in shell.ids]
    if missing:
        problems.append(f"{page}: is not the factory monitor (sidebar, stages, inspection panel, Run list): "
                        f"no element {', '.join(missing)}")
    if shell.source != LIVE:
        problems.append(f'{page}: does not declare <meta name="{SOURCE_META}" content="{LIVE}">')
    if LIVE_SCRIPT not in [path for _, path in own_assets(site, page)]:
        problems.append(f"{page}: does not load /{LIVE_SCRIPT}, which reads the real data")
    body = (site / page).read_bytes()
    for rel in files:
        if not (rel.startswith(recorded) and rel.endswith(".html")):
            continue
        if (site / rel).read_bytes() == body:
            problems.append(f"{page}: is a recorded page of {DEMO_PAGE}, which must not stand in for {LIVE_PAGE}")
        if shell_of(site, rel).source == LIVE:
            problems.append(f"{rel}: a recorded page must not declare {SOURCE_META}={LIVE}")
    return problems


def data_source(site: Path) -> tuple[str, str]:
    """(repository, address of its public snapshots) the built monitor reads, or GuardError."""
    try:
        text = (site / CONFIG_FILE).read_text(encoding="utf-8").strip()
        config = json.loads(text.removeprefix(CONFIG_PREFIX).removesuffix(";")) if text.startswith(CONFIG_PREFIX) else None
    except (OSError, ValueError):
        config = None
    repo, urls = (config.get("repo"), config.get("dataUrls")) if isinstance(config, dict) else (None, None)
    if not isinstance(repo, str) or not isinstance(urls, list):
        raise GuardError(f"{CONFIG_FILE}: does not name the repository (repo) and the snapshots (dataUrls) of the monitor")
    found = []
    for url in urls:
        link = urllib.parse.urlsplit(url) if isinstance(url, str) else None
        if link is None or not link.netloc:
            continue  # the same site: a local preview
        if (link.scheme, link.netloc, link.query, link.fragment) != ("https", DATA_HOST, "", "") \
                or not DATA_PATH.match(link.path) or not link.path.startswith(f"/{repo}/") or ".." in link.path:
            raise GuardError(f"{CONFIG_FILE}: the monitor may read snapshots only from https://{DATA_HOST}/{repo}/<branch>/")
        found.append(url)
    if len(found) != 1:
        raise GuardError(f"{CONFIG_FILE}: must name exactly one snapshot address on https://{DATA_HOST}/{repo}/")
    return repo, found[0]


def check_data(site: Path, repo: str, fetch: release.Fetch = release.http_get, sleep: release.Sleep = time.sleep,
               attempts: int = 3, delay: float = 5.0) -> dict:
    """Read what the built monitor reads: the list of real requests and one of them. GuardError if it cannot be.

    A monitor that has no Run to select, or whose selected Run cannot be
    loaded, is not deployed. No credential is sent.
    """
    named, source = data_source(site)
    if not repo or named != repo:
        raise GuardError(f"{CONFIG_FILE}: the monitor is built for another repository than this one (REPO)")

    def read(name: str) -> dict:
        try:
            status, _, body = fetch(source + name)
            document = json.loads(body.decode("utf-8")) if status == 200 else None
        except (urllib.error.URLError, OSError) as error:
            raise GuardError(f"request failed: {type(error).__name__}") from None
        except ValueError:
            raise GuardError(f"{name} is not JSON") from None
        if status != 200:
            raise GuardError(f"{name}: HTTP {status}")
        if not isinstance(document, dict) or document.get("repo") != repo:
            raise GuardError(f"{name} is not a snapshot of {repo}")
        return document

    detail = "no attempt made"
    for attempt in range(attempts):
        if attempt:
            sleep(delay)
        try:
            listed = read(DATA_INDEX).get("requests")
            numbers = [item.get("number") for item in listed if isinstance(item, dict)] if isinstance(listed, list) else []
            if not numbers or not all(isinstance(n, int) and not isinstance(n, bool) and 0 < n < 10**7 for n in numbers):
                raise GuardError(f"{DATA_INDEX} lists no real request to select")
            selected = read(f"issue-{numbers[0]}.json")
            if selected.get("issue") != numbers[0] or not isinstance(selected.get("known"), dict):
                raise GuardError(f"issue-{numbers[0]}.json is not the snapshot of that request")
            return {"source": source, "requests": len(numbers), "issue": numbers[0]}
        except GuardError as error:
            detail = str(error)
    raise NotReady(f"the real data of the monitor cannot be read from {source} ({detail}); nothing is deployed")


def exposed(site: Path, files: list[str]) -> list[str]:
    """Files that would publish a credential or the name of one."""
    return [f"{rel}: contains a credential or the name of one" for rel in files
            if EXPOSED.search((site / rel).read_bytes())]


class _Form(_Based):
    """What makes / the request form, read from its elements (never from its wording)."""

    def __init__(self) -> None:
        super().__init__()
        self.found: set[str] = set()

    def element(self, tag: str, given: dict[str, str | None]) -> None:
        kind = (given.get("type") or "").lower()
        if tag == "form":
            self.found.add("form")
        elif tag == "textarea" and not {"hidden", "readonly", "disabled"} & set(given):
            self.found.add("textarea")
        elif "disabled" not in given and ((tag == "button" and kind in ("", "submit"))
                                          or (tag == "input" and kind == "submit")):
            self.found.add("submit")
        elif tag == "a" and given.get("href"):
            try:
                path = own_path(PAGES["/"], self.base, given["href"] or "")
            except GuardError:
                path = None  # reported by missing_assets
            if path in (LIVE_PAGE, LIVE_PAGE + "index.html"):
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
    problems = missing_assets(dest, files) + missing_form_parts(dest) + exposed(dest, files)
    if problems:
        raise GuardError("the built portal is not deployable:\n  " + "\n  ".join(problems))
    problems = not_live(dest, files)
    if problems:
        raise NotReady(f"{LIVE_PAGE} is not the factory monitor with the data of real requests yet:\n  "
                       + "\n  ".join(problems))
    data_source(dest)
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
#
# Nothing in this section holds or sends a credential: the preview and the
# public site are read the way a visitor reads them.


def site_get(target: release.Target, path: str, fetch: release.Fetch = release.http_get,
             query: str = "") -> tuple[int, str, bytes]:
    """The only request made to a site: https://<the target's own host><path>[?<query>], without any header.

    Redirects are not followed here.
    """
    if not release.CHECK_PATH.match(path) or "//" in path or ".." in path or not QUERY.match(query):
        raise GuardError(f"refusing to request {(path + '?' + query)[:120]!r}")
    return fetch(f"https://{target.host}{path}" + (f"?{query}" if query else ""))


def elsewhere(location: str, host: str, team: str = "") -> str:
    """'' if a redirect stays on host, else where it leads (never the address itself)."""
    link = urllib.parse.urlsplit(location)
    try:
        port = link.port
    except ValueError:
        return "another host"
    if not link.netloc:
        return ""
    if (link.hostname or "").lower().endswith(".cloudflareaccess.com") or (
            team and (link.hostname or "").lower() == team.lower()):
        return "the login of Cloudflare Access"
    return "" if link.scheme == "https" and link.hostname == host and not port else "another host"


def served_version(target: release.Target, fetch: release.Fetch = release.http_get) -> tuple[dict | None, str]:
    """({'sha', 'build'} the site serves, detail)."""
    try:
        status, _, body = site_get(target, "/" + VERSION_FILE, fetch)
    except (urllib.error.URLError, OSError) as error:
        return None, f"request failed: {type(error).__name__}"
    if status != 200:
        return None, f"HTTP {status} (this portal is not served there)"
    try:
        stamp = json.loads(body.decode("utf-8"))
        version = {"sha": stamp["sha"], "build": stamp["build"]}
    except (ValueError, KeyError, TypeError):
        return None, f"{VERSION_FILE} is not the expected JSON"
    if not all(isinstance(value, str) for value in version.values()):
        return None, f"{VERSION_FILE} is not the expected JSON"
    return version, f"serves {version['sha'][:12]} build {version['build'][:12]}"


def wait_for_version(target: release.Target, version: Mapping[str, str], fetch: release.Fetch,
                     sleep: release.Sleep, attempts: int = 6, delay: float = 10.0) -> None:
    detail = "no attempt made"
    for attempt in range(attempts):
        if attempt:
            sleep(delay)
        served, detail = served_version(target, fetch)
        if served == version:
            return
    raise GuardError(f"{target.name} does not serve {version['sha'][:12]} build {version['build'][:12]}: {detail}")


def get_file(target: release.Target, path: str, fetch: release.Fetch, redirects: int = MAX_REDIRECTS,
             query: str = "") -> tuple[int, bytes, str]:
    """(status, body, final path). Follows only redirects that stay on the target's own host.

    Pages answers /a/index.html, /a.html and /a (of a/index.html) with a
    redirect to /a/, /a and /a/. Every request is built by site_get from the
    target's host and the query asked for, so a redirect to another host (a
    login page included) or to another query ends the request as a failure.
    """
    for _ in range(redirects + 1):
        status, location, body = site_get(target, path, fetch, query)
        if status not in REDIRECTS:
            return status, body, path
        if away := elsewhere(location, target.host):
            return status, b"", f"{path} -> {away}"
        link = urllib.parse.urlsplit(location)
        if link.query != query or not link.path.startswith("/"):
            return status, b"", f"{path} -> another address on the site ({(link.path or '?')[:80]})"
        path = link.path
    return status, b"", f"{path} (too many redirects)"


def check_file(target: release.Target, site: Path, rel: str, path: str, fetch: release.Fetch,
               direct: bool = False, query: str = "", final: str = "") -> str:
    """'' if the site serves exactly the built bytes of rel at path, else why not.

    final: the path the answer must come from after the redirects, if that matters.
    """
    allowed = (200, 404) if rel == NOT_FOUND_PAGE else (200,)
    try:
        status, body, reached = get_file(target, path, fetch, 0 if direct else MAX_REDIRECTS, query)
    except (urllib.error.URLError, OSError) as error:
        return f"request failed: {type(error).__name__}"
    if status not in allowed:
        return f"HTTP {status} at {reached}"
    if final and reached != final:
        return f"answered at {reached}, not at {final}"
    if hashlib.sha256(body).digest() != hashlib.sha256((site / rel).read_bytes()).digest():
        return f"content at {reached} differs from the built file"
    return ""


def route_names() -> list[str]:
    return [path + (f"?{query}" if query else "") for path, query in ROUTES]


def verify_served(target: release.Target, site: Path, files: list[str], version: Mapping[str, str],
                  fetch: release.Fetch = release.http_get, sleep: release.Sleep = time.sleep,
                  attempts: int = 3, delay: float = 5.0) -> list[dict]:
    """Failures ([] if none): the pages, every built file and the shared addresses, byte for byte.

    The served version must be this build before and after the comparison, so
    the result cannot describe a mixture of two deployments. The shared
    addresses (ROUTES) must give the built /dashboard/ page itself: a 404
    page, the recorded demo, a login page or another host all fail.
    """
    wait_for_version(target, version, fetch, sleep)
    live = PAGES[LIVE_PAGE]
    # (name in the report, built file, path, how it is requested)
    wanted: list[tuple[str, str, str, dict]] = [(path, rel, path, {"direct": True}) for path, rel in PAGES.items()]
    wanted += [("/" + rel, rel, "/" + rel, {}) for rel in files]
    wanted += [(name, live, path, {"query": query, "final": LIVE_PAGE})
               for name, (path, query) in zip(route_names(), ROUTES)]
    failures = []
    for name, rel, path, options in wanted:
        detail = "no attempt made"
        for attempt in range(attempts):
            if attempt:
                sleep(delay)
            detail = check_file(target, site, rel, path, fetch, **options)
            if not detail:
                break
        if detail:
            failures.append({"path": name, "file": rel, "detail": detail})
    served, detail = served_version(target, fetch)
    if served != version:
        failures.append({"path": "/" + VERSION_FILE, "file": VERSION_FILE,
                         "detail": f"{target.name} changed during the verification ({detail})"})
    return failures


def probe_public(url: str, team: str = "", attempts: int = 1, delay: float = 5.0,
                 fetch: release.Fetch = release.http_get, sleep: release.Sleep = time.sleep) -> None:
    """The address answers a visitor itself: no login and no other host. Sends no credential."""
    host = release.site_host(url)
    detail = "no attempt made"
    for attempt in range(attempts):
        if attempt:
            sleep(delay)
        try:
            status, location, _ = fetch(f"https://{host}/")
        except (urllib.error.URLError, OSError) as error:
            detail = f"request failed: {type(error).__name__}"
            continue
        if status in REDIRECTS:
            away = elsewhere(location, host, team) or "another address"
            raise GuardError(f"{url} sends visitors to {away}. It cannot be verified without a login, "
                             "so nothing is published from it.")
        if status < 500:
            return
        detail = f"HTTP {status}"
    raise GuardError(f"could not reach {url}: {detail}")


def verify(env: Mapping[str, str], stage: str, site: Path, sha: str, digest: str, url: str,
           fetch: release.Fetch = release.http_get, sleep: release.Sleep = time.sleep) -> dict:
    """Read one stage the way a visitor does and return its verdict (never raises on a mismatch).

    It is refused where the upload token is present: what is requested here
    (the preview, the public site, the public snapshots) must never be able to
    receive it.
    """
    if env.get(DEPLOY_SECRET):
        raise GuardError(f"verify must run without {DEPLOY_SECRET}; only the upload step holds it")
    if stage not in (PREVIEW, PRODUCTION):
        raise GuardError(f"unknown stage: {stage}")
    if not release.SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    target = preview_target(url) if stage == PREVIEW else site_target(env)
    if stage == PRODUCTION and url != target.url:
        raise GuardError(f"production is verified at {target.url} and nowhere else")
    build, files = read_site(site, sha, digest)
    result: dict[str, Any] = {"version": 2, "stage": stage, "project": target.project, "url": target.url,
                              "sha": sha, "digest": digest, "build": build, "files": len(files),
                              "pages": sorted(PAGES), "routes": route_names(), "data": None,
                              "verified": False, "failures": []}
    try:
        result["data"] = check_data(site, env.get("REPO", ""), fetch, sleep)
        probe_public(target.url, env.get("CF_ACCESS_TEAM_DOMAIN", ""), attempts=6, delay=10, fetch=fetch, sleep=sleep)
        result["failures"] = verify_served(target, site, files, {"sha": sha, "build": build}, fetch, sleep)
    except GuardError as error:
        result["failures"] = [{"path": "/", "file": "", "detail": str(error)}]
    result["verified"] = not result["failures"]
    return result


# ---------------------------------------------------------------- uploading
#
# The only section that reads the upload token. It is sent to Cloudflare's API
# (one read of the project) and handed to wrangler, and to nothing else.


def production_branch(env: Mapping[str, str], fetch: release.Fetch = release.http_get) -> str:
    """The branch whose uploads the project serves at its public address, read from Cloudflare."""
    account, token = env.get(ACCOUNT_VAR, ""), env.get(DEPLOY_SECRET, "")
    if not release.ACCOUNT_ID.match(account) or not token:
        raise GuardError(f"{ACCOUNT_VAR} and {DEPLOY_SECRET} are needed to read the Pages project")
    try:
        status, _, body = fetch(f"{API}/accounts/{account}/pages/projects/{PROJECT}",
                                {"Authorization": f"Bearer {token}"})
    except (urllib.error.URLError, OSError) as error:
        raise GuardError(f"the Pages project {PROJECT} could not be read: {type(error).__name__}") from None
    if status != 200:
        raise GuardError(f"the Pages project {PROJECT} could not be read: HTTP {status} "
                         f"(the token of the {ENVIRONMENT} environment must be the one that uploads to it)")
    try:
        document = json.loads(body.decode("utf-8"))
        project = document["result"]
        name, branch = project["name"], project["production_branch"]
    except (ValueError, KeyError, TypeError):
        raise GuardError(f"the answer about the Pages project {PROJECT} is not the expected JSON") from None
    if document.get("success") is not True or name != PROJECT or not isinstance(branch, str):
        raise GuardError(f"the answer about the Pages project {PROJECT} is not the expected JSON")
    return branch


def run_wrangler(site: Path, sha: str, branch: str, env: Mapping[str, str]) -> str:
    """Upload the artifact to one branch of the portal's project. Gets the token and nothing else of ours."""
    child = {key: env[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", ACCOUNT_VAR, DEPLOY_SECRET) if key in env}
    child.update(WRANGLER_SEND_METRICS="false", CI="true")
    # An empty working directory: nothing but the artifact can be picked up.
    with tempfile.TemporaryDirectory() as empty:
        proc = subprocess.run(
            ["npx", "--yes", release.WRANGLER, "pages", "deploy", str(site.resolve()),
             "--project-name", PROJECT, "--branch", branch, "--commit-hash", sha,
             "--commit-message", f"portal {sha}", "--commit-dirty=true"],
            cwd=empty, env=child, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
    print(proc.stdout)
    if proc.returncode != 0:
        raise GuardError(f"wrangler failed for the branch {branch} (exit {proc.returncode})")
    return proc.stdout


def upload_address(log_text: str) -> str:
    """The address of this upload alone, from wrangler's output (the branch alias is not it)."""
    found = set(UPLOAD_ADDRESS.findall(log_text))
    if len(found) != 1:
        raise GuardError(f"expected exactly one upload address of {PROJECT} in the wrangler output, found {len(found)}")
    return found.pop()


def authorize_production(verdict: Any, sha: str, digest: str, build: str, files: int, source: str) -> None:
    """Production is only reachable with the preview's verdict for exactly these bytes and their real data."""
    if not isinstance(verdict, Mapping) or verdict.get("version") != 2 or verdict.get("stage") != PREVIEW:
        raise GuardError("production needs the verdict of the preview verification")
    if verdict.get("verified") is not True or verdict.get("failures") != []:
        raise GuardError("the preview verification did not succeed")
    if (verdict.get("sha"), verdict.get("digest"), verdict.get("build")) != (sha, digest, build):
        raise GuardError("the verdict is for a different commit or artifact")
    if (verdict.get("files"), verdict.get("pages"), verdict.get("routes")) != (files, sorted(PAGES), route_names()):
        raise GuardError("the verdict does not cover every page, file and shared address of the artifact")
    data = verdict.get("data")
    if not isinstance(data, Mapping) or data.get("source") != source or not data.get("requests"):
        raise GuardError("the verdict does not show that the real data of the monitor was read on the preview")
    try:
        preview_target(str(verdict.get("url", "")))
    except GuardError:
        raise GuardError("the verdict was not produced on a preview of this project") from None


def upload(env: Mapping[str, str], stage: str, site: Path, sha: str, digest: str, verdict: Any = None,
           wrangler: Any = run_wrangler, fetch: release.Fetch = release.http_get) -> dict:
    """Upload the artifact to the preview branch, or (with the preview's verdict) to the production branch.

    Everything that could be wrong with the artifact, the verdict or the
    project raises before the upload. Production is not uploaded to again
    when it already serves exactly this build.
    """
    if stage not in (PREVIEW, PRODUCTION):
        raise GuardError(f"unknown stage: {stage}")
    if not release.SHA.match(sha):
        raise GuardError("sha must be a full 40-character commit id")
    target = site_target(env)
    build, files = read_site(site, sha, digest)
    if not_live(site, files):
        raise GuardError(f"{LIVE_PAGE} of the artifact is not the factory monitor with real data")
    result = {"stage": stage, "url": target.url, "uploaded": False}
    if stage == PRODUCTION:
        authorize_production(verdict, sha, digest, build, len(files), data_source(site)[1])
        if served_version(target, fetch)[0] == {"sha": sha, "build": build}:
            return result
    if not env.get(DEPLOY_SECRET):
        raise GuardError(f"secret {DEPLOY_SECRET} is not set on the {ENVIRONMENT} environment")
    branch = production_branch(env, fetch)
    if branch != PRODUCTION_BRANCH:
        raise GuardError(f"the production branch of {PROJECT} is {branch[:60]!r}, not {PRODUCTION_BRANCH!r}: an upload "
                         "could replace the public site without verification, so nothing is uploaded")
    log = wrangler(site, sha, PREVIEW_BRANCH if stage == PREVIEW else PRODUCTION_BRANCH, env)
    address = upload_address(log)
    return {**result, "uploaded": True, "url": address if stage == PREVIEW else target.url}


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


def cmd_build(args: argparse.Namespace) -> None:
    try:
        info = build_site(Path.cwd(), Path(args.out), args.sha)
        data = check_data(Path(args.out), os.environ.get("REPO", ""), release.http_get, time.sleep)
    except NotReady as error:
        # No `current` output: every later job is skipped and nothing reaches Cloudflare.
        mode, reasons = idle(args.event, [str(error)])
        release.emit_output(state=mode)
        report_idle("build", mode, reasons)
        return
    served, _ = served_version(site_target(os.environ), release.http_get)
    current = served == {"sha": info["sha"], "build": info["build"]}
    release.emit_output(state="built", digest=info["digest"], build=info["build"],
                        current="true" if current else "false")
    release.summarize(
        f"### Factory portal built from `{args.sha}`\n\n{info['files']} files, build `{info['build']}`, "
        f"artifact `{info['digest']}`. Real data: {data['requests']} requests listed, #{data['issue']} read."
        + (f"\n\n{SITE_URL} already serves exactly this build. Nothing is deployed." if current else ""))


def read_verdict(path: str | None) -> Any:
    if not path:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise GuardError(f"cannot read {path}") from None


def cmd_upload(args: argparse.Namespace) -> None:
    result = upload(os.environ, args.stage, Path(args.site), args.sha, args.digest, read_verdict(args.verdict),
                    wrangler=run_wrangler, fetch=release.http_get)
    release.emit_output(url=result["url"], uploaded="true" if result["uploaded"] else "false")
    release.summarize(
        f"### Factory portal {args.stage}: "
        + (f"uploaded to {result['url']}" if result["uploaded"] else f"{result['url']} already serves this build"))


def cmd_verify(args: argparse.Namespace) -> None:
    result = verify(os.environ, args.stage, Path(args.site), args.sha, args.digest, args.url,
                    fetch=release.http_get, sleep=time.sleep)
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    rows = "\n".join(f"| `{release.cell(item['path'])}` | {release.cell(item['detail'])} |"
                     for item in result["failures"])
    data = result["data"]
    release.summarize(
        f"### Factory portal {args.stage}: {'verified' if result['verified'] else 'NOT verified'}\n\n"
        "| Item | Value |\n|---|---|\n"
        f"| Commit | `{result['sha']}` |\n"
        f"| Build / artifact | `{result['build']}` / `{result['digest']}` |\n"
        f"| Pages project | `{result['project']}` |\n"
        f"| Read without login at | {result['url']} |\n"
        f"| Factory monitor with real data | {result['url']}{LIVE_PAGE} |\n"
        + (f"| Real data | {data['requests']} requests listed, #{data['issue']} loaded from {data['source']} |\n"
           if data else "")
        + f"| Compared with the built bytes | {len(PAGES)} pages, {result['files']} files, "
        f"{len(ROUTES)} shared addresses ({', '.join(result['routes'])}) |"
        + (f"\n\n| Path | Problem |\n|---|---|\n{rows}" if rows else ""))
    if not result["verified"]:
        raise GuardError(f"the {args.stage} does not serve the built portal: "
                         + "; ".join(f"{item['path']}: {item['detail']}" for item in result["failures"][:5]))
    release.emit_output(verified="true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    stages = (PREVIEW, PRODUCTION)

    p = sub.add_parser("plan")
    p.add_argument("--event", required=True)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("build")
    p.add_argument("--sha", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--event", default="workflow_dispatch", help="automatic events wait instead of failing")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("upload")
    p.add_argument("--stage", required=True, choices=stages)
    p.add_argument("--site", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--verdict", help="the preview's verdict; required for production")
    p.set_defaults(func=cmd_upload)

    p = sub.add_parser("verify")
    p.add_argument("--stage", required=True, choices=stages)
    p.add_argument("--site", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--url", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_verify)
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
