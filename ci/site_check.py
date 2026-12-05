"""Publishability check for the static site under app/ (what would be served publicly)."""
from __future__ import annotations

import fnmatch
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .common import DEV_NOTES_DIR, SECRET_PATTERNS, Finding, read_text

CHECK = "ci-site"
SITE_DIR = "app"
MAX_FILE_BYTES = 5 * 1024 * 1024
FORBIDDEN_NAMES = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.sqlite", "*.sqlite3", "*.db",
                   "id_rsa*", "*.bak", "*.orig", ".DS_Store", ".git", ".gitignore", "*.jsonl", "*.log",
                   # Agent instructions are for the repository, never for the published site.
                   "AGENTS.md", "CLAUDE.md", ".cursorrules", ".cursor")
TEXT_SUFFIXES = (".html", ".htm", ".js", ".mjs", ".css", ".json", ".txt", ".md", ".svg", ".xml", ".csv",
                 ".webmanifest", ".map", ".yaml", ".yml")
BINARY_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".ico", ".woff", ".woff2", ".ttf", ".otf")
# Only reserved documentation domains may appear in addresses: the demo data is fictional.
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_SAFE_EMAIL_DOMAIN = re.compile(r"(^|\.)example\.(com|org|net|jp)$|\.(example|test|invalid)$", re.I)
_SSN = re.compile(r"(?<![\d-])(\d{3})-(\d{2})-(\d{4})(?![\d-])")
_LOCAL_PATH = re.compile(r"(/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/|[A-Z]:\\Users\\)")
_LOCAL_URL = re.compile(r"https?://(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])([:/]|\b)", re.I)
_URL_ATTRS = {"href", "src", "action", "poster", "data"}


def _ssn_is_obviously_fake(area: str, group: str, serial: str) -> bool:
    # Never-issued ranges: these cannot belong to a real person.
    return area in ("000", "666") or area[0] == "9" or group == "00" or serial == "0000"


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.refs: list[tuple[str, str, int, dict[str, str]]] = []
        self.has_title = False
        self.lang: str | None = None
        self.has_html = False
        self.has_charset = False
        self.inline_handlers: list[tuple[str, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        amap = {k.lower(): (v or "") for k, v in attrs}
        line = self.getpos()[0]
        if tag == "html":
            self.has_html = True
            self.lang = amap.get("lang")
        if tag == "title":
            self.has_title = True
        if tag == "meta" and ("charset" in amap or "charset=" in amap.get("content", "").lower()):
            self.has_charset = True
        for key in _URL_ATTRS & amap.keys():
            if amap[key].strip():
                self.refs.append((tag, amap[key].strip(), line, amap))

    handle_startendtag = handle_starttag


def check_html(site: Path, rel: str, text: str) -> list[Finding]:
    out: list[Finding] = []
    path = f"{SITE_DIR}/{rel}"
    page = _Page()
    try:
        page.feed(text)
        page.close()
    except Exception as exc:  # html.parser is lenient; anything raised is a broken page
        return [Finding(CHECK, "html-parse", str(exc), path)]
    if not text.lstrip().lower().startswith("<!doctype html"):
        out.append(Finding(CHECK, "html-doctype", "missing <!doctype html>", path, level="warning"))
    if page.has_html and not page.lang:
        out.append(Finding(CHECK, "html-lang", "<html> needs a lang attribute (accessibility)", path))
    if page.has_html and not page.has_title:
        out.append(Finding(CHECK, "html-title", "page needs a <title>", path))
    if page.has_html and not page.has_charset:
        out.append(Finding(CHECK, "html-charset", "declare <meta charset>", path, level="warning"))
    for tag, url, line, attrs in page.refs:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme in ("mailto", "tel", "data", "blob", "about") or url.startswith("#"):
            continue
        if scheme == "javascript":
            out.append(Finding(CHECK, "html-javascript-url", "javascript: URL", path, line))
        elif scheme == "http" or (not scheme and url.startswith("//")):
            out.append(Finding(CHECK, "insecure-url", f"use https for '{url}'", path, line))
        elif scheme == "https":
            if tag == "script" and not attrs.get("integrity"):
                out.append(Finding(CHECK, "external-script-no-sri",
                                   f"third-party script '{url}' needs integrity= or must be vendored", path, line))
            elif tag == "link" and "stylesheet" in attrs.get("rel", "").lower() and not attrs.get("integrity"):
                out.append(Finding(CHECK, "external-style-no-sri", f"external stylesheet '{url}'", path, line,
                                   level="warning"))
        elif scheme:
            out.append(Finding(CHECK, "unknown-url-scheme", f"'{url}'", path, line, level="warning"))
        else:
            target = unquote(parts.path)
            if not target:
                continue
            base = site if target.startswith("/") else (site / rel).parent
            resolved = (base / target.lstrip("/")).resolve()
            if site.resolve() not in (resolved, *resolved.parents):
                out.append(Finding(CHECK, "link-escapes-site", f"'{url}' points outside {SITE_DIR}/", path, line))
            elif not (resolved.is_file() or (resolved.is_dir() and (resolved / "index.html").is_file())):
                out.append(Finding(CHECK, "broken-link", f"'{url}' does not exist in {SITE_DIR}/", path, line))
    return out


def check_text(rel: str, text: str) -> list[Finding]:
    out: list[Finding] = []
    path = f"{SITE_DIR}/{rel}"
    secrets = [(name, re.compile(rx)) for name, rx in SECRET_PATTERNS]
    for no, line in enumerate(text.splitlines(), 1):
        for name, rx in secrets:
            if rx.search(line):
                out.append(Finding(CHECK, "secret-" + name, "credential-shaped string in public file", path, no))
        for m in _SSN.finditer(line):
            if not _ssn_is_obviously_fake(*m.groups()):
                out.append(Finding(CHECK, "pii-ssn",
                                   "SSN-shaped value in a plausible range; demo data must be visibly fictional "
                                   "(use 000-, 666- or 9xx- prefixes)", path, no))
        for m in _EMAIL.finditer(line):
            if not _SAFE_EMAIL_DOMAIN.search(m.group(1)):
                out.append(Finding(CHECK, "pii-email",
                                   f"address at '{m.group(1)}'; use example.com/.example/.test", path, no))
        if _LOCAL_PATH.search(line):
            out.append(Finding(CHECK, "local-path", "developer machine path in public file", path, no))
        if _LOCAL_URL.search(line):
            out.append(Finding(CHECK, "localhost-url", "public page refers to a localhost URL", path, no))
        if DEV_NOTES_DIR in line:
            out.append(Finding(CHECK, "dev-notes-reference", "public file references development notes", path, no))
    return out


def run(root: Path) -> tuple[list[Finding], list[str]]:
    site = root / SITE_DIR
    if not site.is_dir():
        return [], [f"NOT RUN: no {SITE_DIR}/ directory yet; nothing publishable was inspected"]
    findings: list[Finding] = []
    files = sorted(p for p in site.rglob("*") if p.is_file() or p.is_symlink())
    html_count = 0
    for p in files:
        rel = p.relative_to(site).as_posix()
        path = f"{SITE_DIR}/{rel}"
        if p.is_symlink():
            findings.append(Finding(CHECK, "symlink", "symlinks are not publishable", path))
            continue
        if any(fnmatch.fnmatchcase(part.lower(), pat.lower()) for part in rel.split("/") for pat in FORBIDDEN_NAMES):
            findings.append(Finding(CHECK, "forbidden-file", "this file type must not be published", path))
            continue
        if p.stat().st_size > MAX_FILE_BYTES:
            findings.append(Finding(CHECK, "file-too-large", f"{p.stat().st_size} bytes", path))
            continue
        suffix = p.suffix.lower()
        if suffix in BINARY_SUFFIXES:
            # Images and fonts are not parsed, but their bytes are still scanned for credentials.
            raw = p.read_bytes().decode("latin-1")
            for name, rx in SECRET_PATTERNS:
                if re.search(rx, raw):
                    findings.append(Finding(CHECK, "secret-" + name, "credential-shaped string in public file", path))
            continue
        if suffix not in TEXT_SUFFIXES:
            findings.append(Finding(CHECK, "unknown-file-type",
                                    "only known text, image and font types are publishable", path))
            continue
        text = read_text(p, limit=MAX_FILE_BYTES)
        if text is None:
            findings.append(Finding(CHECK, "not-text", "file with a text extension is not readable as text", path))
            continue
        findings += check_text(rel, text)
        if suffix in (".html", ".htm"):
            html_count += 1
            findings += check_html(site, rel, text)
    if not (site / "index.html").is_file():
        findings.append(Finding(CHECK, "index-missing", f"{SITE_DIR}/index.html is required", SITE_DIR))
    notes = [f"{len(files)} files, {html_count} html pages inspected"]
    declared, problem = service_declaration(site)
    if problem:
        findings.append(problem)
    elif declared:
        notes.append(f"{SITE_DIR}/service.json declares the government API: {', '.join(declared)}")
    return findings, notes


def service_declaration(site: Path) -> tuple[list[str], Finding | None]:
    """(declared procedures, finding). The declaration switches the shared API runtime on at release,
    so a malformed one never passes as "just another JSON file"."""
    from runner.service_contract import SERVICE_PATH, ContractError, read_service  # the one definition of the shape

    try:
        config = read_service(site)
    except ContractError as error:
        return [], Finding(CHECK, "service-contract", str(error), SERVICE_PATH)
    return (list(config["procedures"]) if config else []), None
