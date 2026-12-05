"""Fixed local tests for the static app.

These are the same for every issue and never execute generated code: files
are only read and parsed. (`node --check`, when node exists, parses a script
without running it.)
"""

import json
import os
import posixpath
import re
import shutil
import subprocess
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

from ci import gate

ENTRY = "index.html"
TEXT_EXTENSIONS = (".html", ".css", ".js", ".json", ".svg", ".txt", ".md")
MAX_APP_BYTES = 2_000_000

CHECK_IDS = (
    "entry",
    "encoding",
    "html-structure",
    "html-forbidden",
    "local-refs",
    "no-external-resources",
    "js-forbidden",
    "css-forbidden",
    "json-parse",
    "no-secrets",
    "size",
    "js-syntax",
)

_FORBIDDEN_TAGS = {"iframe", "frame", "object", "embed", "base", "applet"}
_RESOURCE_ATTRS = {
    "script": ("src",),
    "link": ("href",),
    "img": ("src", "srcset"),
    "source": ("src", "srcset"),
    "audio": ("src",),
    "video": ("src", "poster"),
    "track": ("src",),
    "input": ("src",),
    "use": ("href", "xlink:href"),
    "image": ("href", "xlink:href"),
}
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_EXTERNAL_URL = re.compile(r"(?:https?:|wss?:|ftp:)?//[A-Za-z0-9\[]", re.I)
_ALLOWED_URL_PREFIXES = ("http://www.w3.org/",)

_JS_FORBIDDEN = (
    (re.compile(r"\beval\s*\("), "eval()"),
    (re.compile(r"\bnew\s+Function\b"), "new Function"),
    (re.compile(r"\bdocument\s*\.\s*write(ln)?\s*\("), "document.write"),
    (re.compile(r"\bfetch\s*\("), "fetch()"),
    (re.compile(r"\bXMLHttpRequest\b"), "XMLHttpRequest"),
    (re.compile(r"\bWebSocket\b"), "WebSocket"),
    (re.compile(r"\bEventSource\b"), "EventSource"),
    (re.compile(r"\bsendBeacon\b"), "sendBeacon"),
    (re.compile(r"\bimportScripts\b"), "importScripts"),
    (re.compile(r"\bimport\s*\("), "dynamic import()"),
    (re.compile(r"\bdocument\s*\.\s*cookie\b"), "document.cookie"),
)
_CSS_FORBIDDEN = (
    (re.compile(r"@import\b", re.I), "@import"),
    (re.compile(r"\bexpression\s*\(", re.I), "expression()"),
    (re.compile(r"javascript\s*:", re.I), "javascript: URL"),
)
_SECRETS = (
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), "GitHub token"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"), "GitHub token"),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"), "Anthropic API key"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private key"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "Slack token"),
)


@dataclass(frozen=True)
class Finding:
    check: str
    path: str
    message: str

    def to_dict(self):
        return {"check": self.check, "path": self.path, "message": self.message}

    def __str__(self):
        return f"[{self.check}] {self.path}: {self.message}"


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.doctype = False
        self.lang = None
        self.title = ""
        self.charset = False
        self.viewport = False
        self.tags = []  # (tag, attrs dict)
        self.scripts = []  # inline script text
        self.styles = []
        self._in = None

    def handle_decl(self, decl):
        if decl.lower().startswith("doctype html"):
            self.doctype = True

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        self.tags.append((tag, a))
        if tag == "html":
            self.lang = a.get("lang")
        elif tag == "meta":
            if "charset" in a:
                self.charset = True
            if a.get("name", "").lower() == "viewport":
                self.viewport = True
        elif tag == "title":
            self._in = "title"
        elif tag == "script" and "src" not in a:
            self._in = "script"
            self.scripts.append("")
        elif tag == "style":
            self._in = "style"
            self.styles.append("")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self._in = None

    def handle_endtag(self, tag):
        if tag == self._in:
            self._in = None

    def handle_data(self, data):
        if self._in == "title":
            self.title += data
        elif self._in == "script":
            self.scripts[-1] += data
        elif self._in == "style":
            self.styles[-1] += data


def _is_external(url):
    return bool(_EXTERNAL_URL.match(url.strip()))


def _srcset_urls(value):
    return [part.strip().split()[0] for part in value.split(",") if part.strip()]


def _check_local_ref(app_dir, html_rel, url, out, check="local-refs"):
    target = url.strip().split("#", 1)[0].split("?", 1)[0]
    if not target:
        return
    if target.startswith("/"):
        out.append(Finding(check, html_rel, f"ルート相対のパスは使えません: {url[:80]}"))
        return
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(html_rel), target))
    if joined.startswith("../") or joined == "..":
        out.append(Finding(check, html_rel, f"app/ の外を参照しています: {url[:80]}"))
        return
    full = os.path.join(app_dir, *joined.split("/"))
    if not os.path.isfile(full) or os.path.islink(full):
        out.append(Finding(check, html_rel, f"参照先のファイルがありません: {url[:80]}"))


def _scan_patterns(check, rel, text, patterns, out):
    for pattern, label in patterns:
        if pattern.search(text):
            out.append(Finding(check, rel, f"使用禁止: {label}"))


def _scan_external_urls(rel, text, out):
    for m in re.finditer(r"(?:https?|wss?|ftp)://[^\s\"'`)<>]+", text, re.I):
        if not m.group(0).startswith(_ALLOWED_URL_PREFIXES):
            out.append(
                Finding("no-external-resources", rel, f"外部 URL があります: {m.group(0)[:80]}")
            )
            return


def _check_html(app_dir, rel, text, out):
    page = _Page()
    try:
        page.feed(text)
        page.close()
    except Exception as exc:  # html.parser is lenient; this is a real break
        out.append(Finding("html-structure", rel, f"HTML を解析できません: {exc}"))
        return
    if rel == ENTRY:
        if not page.doctype:
            out.append(Finding("html-structure", rel, "<!doctype html> がありません"))
        if not page.lang:
            out.append(Finding("html-structure", rel, "<html lang> がありません"))
        if not page.title.strip():
            out.append(Finding("html-structure", rel, "<title> が空です"))
        if not page.charset:
            out.append(Finding("html-structure", rel, "<meta charset> がありません"))
        if not page.viewport:
            out.append(Finding("html-structure", rel, '<meta name="viewport"> がありません'))
    for tag, attrs in page.tags:
        if tag in _FORBIDDEN_TAGS:
            out.append(Finding("html-forbidden", rel, f"<{tag}> は使えません"))
        if tag == "meta" and attrs.get("http-equiv", "").lower() == "refresh":
            out.append(Finding("html-forbidden", rel, "meta refresh は使えません"))
        for name, value in attrs.items():
            if name.startswith("on"):
                _scan_patterns("js-forbidden", rel, value, _JS_FORBIDDEN, out)
                _scan_external_urls(rel, value, out)
            if name in ("href", "src", "action", "formaction", "xlink:href"):
                scheme = value.strip().lower().replace("\t", "").replace("\n", "")
                if scheme.startswith(("javascript:", "vbscript:", "data:text/html")):
                    out.append(Finding("html-forbidden", rel, f"{name} に実行可能な URL があります"))
        if tag == "form" and attrs.get("action", "").strip() not in ("", "#"):
            out.append(Finding("html-forbidden", rel, "form の action で送信先は指定できません"))
        for name in _RESOURCE_ATTRS.get(tag, ()):
            if name not in attrs:
                continue
            values = _srcset_urls(attrs[name]) if name == "srcset" else [attrs[name]]
            for url in values:
                if _is_external(url):
                    out.append(
                        Finding("no-external-resources", rel, f"<{tag}> が外部を読み込みます: {url[:80]}")
                    )
                elif url.strip().lower().startswith("data:"):
                    if tag != "img":
                        out.append(Finding("no-external-resources", rel, f"<{tag}> の data: URL は使えません"))
                elif _SCHEME.match(url.strip()):
                    out.append(Finding("no-external-resources", rel, f"<{tag}> の URL が不正です: {url[:80]}"))
                else:
                    _check_local_ref(app_dir, rel, url, out)
        if tag == "a":
            href = attrs.get("href", "").strip()
            if href and not href.startswith("#") and not _SCHEME.match(href) and not _is_external(href):
                _check_local_ref(app_dir, rel, href, out)
    for script in page.scripts:
        _scan_patterns("js-forbidden", rel, script, _JS_FORBIDDEN, out)
        _scan_external_urls(rel, script, out)
    for style in page.styles:
        _scan_patterns("css-forbidden", rel, style, _CSS_FORBIDDEN, out)
        _scan_external_urls(rel, style, out)


def _node_syntax(path, rel, out, node):
    try:
        proc = subprocess.run(
            [node, "--check", path],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=os.path.dirname(path),
            env={"PATH": os.environ.get("PATH", "")},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        out.append(Finding("js-syntax", rel, f"構文チェックを実行できません: {exc}"))
        return
    if proc.returncode != 0:
        lines = [l for l in proc.stderr.splitlines() if "SyntaxError" in l]
        out.append(Finding("js-syntax", rel, (lines[0] if lines else "構文エラー")[:200]))


def run_fixed_checks(app_dir, node="auto"):
    """Return (findings, checks_run). No findings means the fixed tests pass."""
    out = []
    ran = [c for c in CHECK_IDS if c != "js-syntax"]
    if node == "auto":
        node = shutil.which("node")
    if node:
        ran.append("js-syntax")
    if not os.path.isdir(app_dir) or os.path.islink(app_dir):
        return [Finding("entry", "app", "app/ がありません")], ran
    if not os.path.isfile(os.path.join(app_dir, ENTRY)):
        out.append(Finding("entry", ENTRY, "app/index.html がありません"))
    total = 0
    for dirpath, dirnames, filenames in os.walk(app_dir, followlinks=False):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, app_dir).replace(os.sep, "/")
            if os.path.islink(full) or not os.path.isfile(full):
                out.append(Finding("entry", rel, "通常ファイルではありません"))
                continue
            total += os.path.getsize(full)
            if not name.lower().endswith(TEXT_EXTENSIONS):
                continue
            with open(full, "rb") as fh:
                raw = fh.read()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                out.append(Finding("encoding", rel, "UTF-8 ではありません"))
                continue
            _scan_patterns("no-secrets", rel, text, _SECRETS, out)
            lower = name.lower()
            if lower.endswith(".html"):
                _check_html(app_dir, rel, text, out)
            elif lower.endswith(".js"):
                _scan_patterns("js-forbidden", rel, text, _JS_FORBIDDEN, out)
                _scan_external_urls(rel, text, out)
                if node:
                    _node_syntax(full, rel, out, node)
            elif lower.endswith(".css"):
                _scan_patterns("css-forbidden", rel, text, _CSS_FORBIDDEN, out)
                _scan_external_urls(rel, text, out)
            elif lower.endswith(".svg"):
                if re.search(r"<\s*script\b|\son[a-z]+\s*=|<\s*foreignObject\b", text, re.I):
                    out.append(Finding("html-forbidden", rel, "SVG にスクリプトがあります"))
                _scan_external_urls(rel, text, out)
            elif lower.endswith(".json"):
                try:
                    json.loads(text)
                except ValueError as exc:
                    out.append(Finding("json-parse", rel, f"JSON として読めません: {exc}"[:200]))
    if total > MAX_APP_BYTES:
        out.append(Finding("size", "app", f"app/ が大きすぎます（{total} バイト）"))
    return out, ran


def verify_candidate(root, changed_paths, node="auto", extra=None):
    """Every local check a candidate must pass before the runner or the repair loop may push it.

    The fixed tests for app/ run first, then ci.gate: the read-only repository checks and,
    when the candidate is this repository and the pinned tools are installed, the same
    `ci.checks all` that GitHub Actions runs. `extra` is a further read-only check
    (root -> list of findings). Returns (findings, ran, not_run); a check listed in
    `not_run` did not pass, it was not executed here.

    JavaScript in app/ needs Node.js for its syntax check. Without it a candidate of
    this repository is refused; only a fixture repository gets the check listed in
    `not_run`. A candidate without JavaScript does not need Node.js.
    """
    app = os.path.join(root, "app")
    found, ran = run_fixed_checks(app, node=node)
    findings = [str(f) for f in found] + (extra(root) if extra else [])
    not_run = []
    has_js = any(name.lower().endswith(".js") for _, _, names in os.walk(app) for name in names)
    if has_js and "js-syntax" not in ran:
        if gate.is_factory_repository(Path(root)):
            findings.append(str(Finding("js-syntax", "app", "Node.js（node コマンド）が見つからないため、JavaScript の"
                                        "構文を検査できません。Node.js を入れて PATH に通してください")))
        else:
            not_run.append("js-syntax: Node.js（node コマンド）が見つかりません")
    if not findings:  # the gate's full run is slow: only for a candidate the fixed tests accept
        result = gate.run(root, changed_paths)
        findings += result.findings
        ran = ran + result.ran
        not_run += result.not_run
    return findings, ran, not_run
