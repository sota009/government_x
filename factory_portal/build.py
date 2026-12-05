"""Build the hosted portal: copy an explicit allowlist of public static files into a directory.

    python3 -m factory_portal build --out OUTPUT_DIRECTORY

Nothing is globbed: a file is published only if it is named in ASSETS below.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO = "sota009/government_x"
# The account whose comments, pull requests and review verdicts count as the factory's own records
# (the service login of factory/, see factory/README.md). The dashboard ignores everyone else's.
OPERATOR = "o-shina"
DATA_BRANCH = "dashboard-data"  # public branch that holds the dashboard's published snapshots
ISSUE_TEMPLATE = "app-request.yml"
ISSUE_FIELD = "request"
ISSUE_TEMPLATE_PATH = f".github/ISSUE_TEMPLATE/{ISSUE_TEMPLATE}"
MAX_REQUEST_CHARS = 4000  # same limit as intake.safety.MAX_REQUEST_CHARS
# github.com answers 414 above ~8150 characters and 500 from ~7000. A signed-out visitor is sent to
# /login?return_to=<the whole URL, encoded again>, which must fit too (measured: 6801 works, 7641 fails).
MAX_URL_CHARS = 6500

# GitHub issue form field ids: "alpha-numeric characters, -, and _"; the id is the URL query key.
FIELD_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
RESERVED_QUERY_KEYS = frozenset({"template", "title", "body", "labels", "assignees", "milestone", "projects", "type"})

DEMO = "demo/replay/"
# Data files the replay reads from its own copy. The live monitor reads the same files from gov/demo/data,
# so these are the replay's English versions and the monitor keeps its source.
REPLAY_DATA = {"gov_baseline.json": "gov/demo/replay-data/gov_baseline.json"}
_DASHBOARD_DATA = (
    "capabilities-catalog.json",
    "certificate-app.gov-manifest.json",
    "gov_baseline.json",
    "journey.json",
    "manifests.json",
    "once-only-app.gov-manifest.json",
    "run-capabilities.json",
    "operations.json",
    "accountability/index.json",
    "accountability/inc_f6_resolved.json",
    "accountability/inc_f7_leaky.json",
    "accountability/published/agency_inc_f6_resolved.json",
    "accountability/published/public_inc_f6_resolved.json",
)

_DASHBOARD_SCRIPTS = ("dashboard-app.js", "demo-copy.js", "motion-widgets.js", "factory-board.js", "accountability-redact.js")

# published path -> source path (both relative, POSIX).
# /dashboard/ is the factory monitor of gov/demo showing real requests: the same page, made by monitor_page()
# below, with the same scripts beside it and static/monitor.js feeding it what static/dashboard.js reads from
# GitHub. The reference files its script loads at start are beside it too; the recorded logs are not.
# /dashboard/detail/ lists the evidence of one request as plain text. The recorded sample replay of gov/demo
# is published unmodified under /demo/replay/ and shown inside /demo/, a page that labels it as a demo.
ASSETS: dict[str, str] = {
    "index.html": "factory_portal/static/index.html",
    "404.html": "factory_portal/static/404.html",
    "static/portal.js": "factory_portal/static/portal.js",
    "static/portal.css": "factory_portal/static/portal.css",
    "static/app.css": "intake/static/app.css",
    "static/dashboard.js": "factory_portal/static/dashboard.js",
    "static/dashboard.css": "factory_portal/static/dashboard.css",
    "static/monitor.js": "factory_portal/static/monitor.js",
    # The form and the live dashboard read this file for the names of the capabilities.
    "capabilities/catalog.json": "gov/capabilities/catalog.json",
    "dashboard/index.html": "gov/demo/dashboard.html",
    **{f"dashboard/{name}": f"gov/demo/{name}" for name in _DASHBOARD_SCRIPTS},
    **{f"dashboard/data/{name}": f"gov/demo/data/{name}" for name in _DASHBOARD_DATA},
    "dashboard/detail/index.html": "factory_portal/static/dashboard.html",
    "demo/index.html": "factory_portal/static/demo.html",
    # dashboard-app.js reads ../capabilities/catalog.json first, relative to the page it runs in.
    "demo/capabilities/catalog.json": "gov/capabilities/catalog.json",
    f"{DEMO}index.html": "gov/demo/dashboard.html",
    **{f"{DEMO}{name}": f"gov/demo/{name}" for name in _DASHBOARD_SCRIPTS},
    f"{DEMO}sample-log.jsonl": "gov/demo/sample-log.jsonl",
    f"{DEMO}runs/run_ward_office_live.jsonl": "gov/demo/runs/run_ward_office_live.jsonl",
    **{f"{DEMO}data/{name}": REPLAY_DATA.get(name, f"gov/demo/data/{name}") for name in _DASHBOARD_DATA},
}
GENERATED = ("static/config.js",)
TEMPLATED = frozenset({"index.html", "dashboard/detail/index.html"})
MONITOR = "dashboard/index.html"
# What marks /dashboard/ as the monitor wired to real data (deploy/factory_portal_pages.py requires it).
MONITOR_META = '<meta name="factory-dashboard-source" content="live">'
# Until static/monitor.js has run, the places where the page's own first text is the sample's stay hidden
# (it removes this element). If that script never runs, they stay hidden: no sample wording, no status.
MONITOR_GUARD = ('<style id="factory-live-guard">#railSub,#viewNav,#promoStrip,#morphIsland,#commandPalette,'
                 '#demoDataNote,#storageMeter{visibility:hidden}</style>')
_MONITOR_HEAD = '<meta charset="utf-8">'
_MONITOR_APP = '<script src="./dashboard-app.js"></script>'
_MONITOR_LOG = re.compile(r"const EMBEDDED_LOG = String\.raw`[^`]*`;")
FORBIDDEN_SOURCE_ROOTS = ("app", ".git", ".github", "e2e")
FORBIDDEN_PARTS = frozenset({"tests", "testdata", "fixtures", ".state", "__pycache__", "node_modules"})


class BuildError(Exception):
    pass


def default_root() -> Path:
    return Path(__file__).resolve().parent.parent


def issue_form_url() -> str:
    return f"https://github.com/{REPO}/issues/new?template={ISSUE_TEMPLATE}"


CI_WORKFLOW_PATH = ".github/workflows/pr-checks.yml"
CI_GATE_JOB = "factory-ci"


def ci_children(root: Path | None = None) -> list[str]:
    """The jobs the gate job of pr-checks.yml waits for, as that workflow names them ([] if it is not in the tree).

    The dashboard shows GitHub Actions at work when one of them runs on a pull request's commit before the
    gate job exists; read from the workflow so that a job added there is known here without another edit.
    """
    path = (root or default_root()) / CI_WORKFLOW_PATH
    if not path.is_file():
        return []
    job = re.search(rf"(?ms)^  {re.escape(CI_GATE_JOB)}:\n(.*?)(?=^  \S|\Z)", path.read_text(encoding="utf-8"))
    needs = re.search(r"(?m)^    needs:\s*\[([^\]\n]*)\]\s*$", job.group(1)) if job else None
    names = [name.strip() for name in needs.group(1).split(",")] if needs else []
    if not names or not all(re.fullmatch(r"[A-Za-z0-9_-]{1,60}", name) for name in names):
        raise BuildError(f"{CI_WORKFLOW_PATH}: the job {CI_GATE_JOB} must list its jobs as needs: [a, b]")
    return names


def portal_config(root: Path | None = None) -> dict:
    return {
        "ciChildren": ci_children(root),
        "repo": REPO,
        "operator": OPERATOR,
        "issueFormUrl": issue_form_url(),
        "field": ISSUE_FIELD,
        "maxUrlChars": MAX_URL_CHARS,
        "catalogUrl": "/capabilities/catalog.json",
        # Optional published snapshots (issue-<n>.json, index.json) the dashboard falls back to when the
        # visitor's anonymous GitHub quota is used up; the newest readable one is used. Nothing in this
        # package writes them. Same origin: a local preview. The branch: what the hosted portal reads.
        "dataUrls": ["/dashboard-data/", f"https://raw.githubusercontent.com/{REPO}/{DATA_BRANCH}/"],
    }


def check_field_id(field: str = ISSUE_FIELD) -> None:
    if not FIELD_ID_RE.fullmatch(field) or field.lower() in RESERVED_QUERY_KEYS:
        raise BuildError(f"'{field}' cannot be used as an issue form field id in a URL")


def check_issue_form(root: Path) -> bool:
    """True if the official form declares the field; False if the form is not in the tree yet."""
    check_field_id()
    path = root / ISSUE_TEMPLATE_PATH
    if not path.is_file():
        return False
    declared = re.search(rf"^\s*(?:-\s+)?id:\s*[\"']?{re.escape(ISSUE_FIELD)}[\"']?\s*(?:#.*)?$",
                         path.read_text(encoding="utf-8"), re.M)
    if not declared:
        raise BuildError(f"{ISSUE_TEMPLATE_PATH} has no field with id '{ISSUE_FIELD}'")
    return True


def _source(root: Path, rel: str) -> Path:
    parts = Path(rel).parts
    if parts[0] in FORBIDDEN_SOURCE_ROOTS or FORBIDDEN_PARTS.intersection(parts) or ".." in parts:
        raise BuildError(f"{rel} is not a publishable source")
    path = root / rel
    if path.is_symlink() or not path.is_file():
        raise BuildError(f"missing source file: {rel}")
    if root.resolve() not in path.resolve().parents:
        raise BuildError(f"{rel} is outside the repository")
    return path


def monitor_page(page: str) -> str:
    """gov/demo's monitor page as /dashboard/: same markup and scripts, real data instead of the sample.

    The page loses its embedded sample log and gets the collector and the script that feeds it.
    """
    for part in (_MONITOR_HEAD, _MONITOR_APP):
        if page.count(part) != 1:
            raise BuildError(f"gov/demo/dashboard.html must contain {part} exactly once")
    page, logs = _MONITOR_LOG.subn('const EMBEDDED_LOG = "";', page)
    if logs != 1:
        raise BuildError("gov/demo/dashboard.html must define EMBEDDED_LOG exactly once")
    page = page.replace(_MONITOR_HEAD, f'{_MONITOR_HEAD}\n<meta name="referrer" content="no-referrer">\n{MONITOR_META}\n{MONITOR_GUARD}')
    return page.replace(_MONITOR_APP, f'{_MONITOR_APP}\n<script src="/static/config.js"></script>\n'
                        '<script src="/static/dashboard.js"></script>\n<script src="/static/monitor.js"></script>')


def build(out: Path, root: Path | None = None, *, require_issue_form: bool = False) -> list[str]:
    """Write the site into `out` (must be new or empty). Returns the published paths."""
    root = (root or default_root()).resolve()
    out = out.resolve()
    if out == root or out in root.parents:
        raise BuildError("the output directory must not contain the repository")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise BuildError(f"{out} exists and is not empty; choose a new or empty directory")
    if not check_issue_form(root):
        message = f"{ISSUE_TEMPLATE_PATH} is not in this tree; the form will open it on {REPO}"
        if require_issue_form:
            raise BuildError(message)
        print(f"warning: {message}", file=sys.stderr)

    sources = {dest: _source(root, rel) for dest, rel in ASSETS.items()}
    replacements = {"{{REPO}}": REPO, "{{ISSUE_FORM_URL}}": issue_form_url(),
                    "{{MAX_REQUEST_CHARS}}": str(MAX_REQUEST_CHARS)}
    for dest, src in sources.items():
        target = out / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        data = src.read_bytes()
        if dest in TEMPLATED:
            text = data.decode("utf-8")
            for key, value in replacements.items():
                text = text.replace(key, value)
            data = text.encode("utf-8")
        if dest == MONITOR:
            data = monitor_page(data.decode("utf-8")).encode("utf-8")
        target.write_bytes(data)
    config = json.dumps(portal_config(root), ensure_ascii=True, sort_keys=True)
    (out / "static" / "config.js").write_text(f"window.FACTORY_PORTAL_CONFIG = {config};\n", encoding="utf-8")
    return sorted([*ASSETS, *GENERATED])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m factory_portal")
    sub = parser.add_subparsers(dest="command", required=True)
    cmd = sub.add_parser("build", help="write the static site into a new or empty directory")
    cmd.add_argument("--out", required=True, type=Path, metavar="OUTPUT_DIRECTORY")
    cmd.add_argument("--require-issue-form", action="store_true",
                     help=f"fail if {ISSUE_TEMPLATE_PATH} is not in the tree")
    args = parser.parse_args(argv)
    try:
        files = build(args.out, require_issue_form=args.require_issue_form)
    except BuildError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {len(files)} files to {args.out}")
    return 0
