"""Open a generated app in a real browser, operate it once, and see that a result appears.

    python3 -m runner.gov_output_ui --app app [--browser /path/to/chromium] [--required]
    python3 -m runner.gov_output_ui --doctor       # which browser was found, and does it start

The static rules of runner/gov_output.py say that the screen has a control and
an empty result region. Only a browser can tell that using the control fills
the region. This is that check, for a person or a job that has Chromium:

  0. Nothing is executed unless app/ passes the runner's fixed tests
     (runner/checks.py: no fetch, XMLHttpRequest, WebSocket, external URL...)
     and the static rules of runner/gov_output.py.
  1. app/ is copied to a temporary directory; the copy's index.html gets a
     probe script appended (the files under test are never changed).
  2. Headless Chromium loads the copy from disk. Its own sandbox stays on, no
     host name resolves, every connection (loopback included) is sent to a
     proxy address where nothing listens, and WebRTC may not open sockets of
     its own. Its environment holds PATH and a temporary HOME only: no token.
  3. The probe uses each enabled `data-gov-action` control the way a resident
     would (a change on select/checkbox/radio, then a click on each button)
     and records the text of every `data-gov-result` region before and after.
  4. The run passes when no script error occurred and at least one region
     that was empty now has text.

An app whose `gov-manifest.json` lists no capability (or that has none)
declares no government screen: there is nothing to operate and the command
says so and exits 0.

Exit codes: 0 passed or nothing declared, 1 failed, 2 not run (no browser, or
it could not start). "Not run" is not a pass: with `--required`, the form for
a gate, it is exit 1.

This executes generated JavaScript, which the runner's fixed tests never do.
The flags above are a browser-level guard, not an operating-system sandbox:
run it where a leak would cost nothing (a CI job without secrets), not next to
credentials.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .checks import run_fixed_checks
from .gov_output import ATTR_ACTION, ATTR_RESULT, MANIFEST_FILE, SCREEN_FILE, listed_capabilities, parse_manifest, tree_findings

PROBE_ATTRIBUTE = "data-gov-ui-probe"
BROWSER_ENV = "GOV_OUTPUT_UI_BROWSER"
# In this order: a packaged Chrome first. On Ubuntu 23.10+ only a browser installed where the system's
# AppArmor profile expects it may create the user namespace its sandbox needs; a Chromium unpacked elsewhere
# aborts with "No usable sandbox!". The sandbox is never switched off to get around that.
_BROWSER_NAMES = ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser", "chrome-headless-shell")
_CACHES = ("Library/Caches/ms-playwright", ".cache/ms-playwright")  # below the home directory
TIMEOUT_SECONDS = 60
DEAD_PROXY = "127.0.0.1:9"  # the discard port: nothing listens, so every proxied connection is refused


# How to get a browser this check supports, shown whenever none could be used. chrome-headless-shell needs no
# display, so it also runs in a background service or an SSH session where the desktop Chrome app cannot.
SUPPLY_HINT = (
    "用意のしかた: `npx --yes playwright@1.65.2 install chromium-headless-shell`（利用者のキャッシュに入り、自動で見つかります）。"
    f"または chrome-headless-shell / Chrome の実行ファイルを環境変数 {BROWSER_ENV} か --browser に指定します。"
    "確認: `python3 -m runner.gov_output_ui --doctor`"
)
CANARY = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>canary</title></head><body>
<button type="button" id="b" __ACTION__>go</button><p id="r" role="status" __RESULT__></p>
<script>document.getElementById("b").addEventListener("click", function () { document.getElementById("r").textContent = "ok"; });</script>
</body></html>
""".replace("__ACTION__", ATTR_ACTION).replace("__RESULT__", ATTR_RESULT)


class BrowserUnavailable(RuntimeError):
    """The browser could not be started or did not finish: the page was not judged."""

PROBE = """
<script>
(function () {
  var errors = [];
  window.addEventListener("error", function (e) { errors.push(String(e.message || e.type)); });
  window.addEventListener("unhandledrejection", function (e) { errors.push(String(e.reason)); });
  function texts() {
    return Array.prototype.map.call(document.querySelectorAll("[__RESULT__]"), function (el) {
      return (el.value !== undefined && el.tagName !== "OUTPUT" ? el.value : el.textContent || "").trim();
    });
  }
  function fire(el, type) { el.dispatchEvent(new Event(type, { bubbles: true })); }
  window.addEventListener("load", function () {
    var before = texts(), operated = [];
    var controls = Array.prototype.filter.call(document.querySelectorAll("[__ACTION__]"), function (el) { return !el.disabled; });
    controls.forEach(function (el) {
      var kind = el.tagName === "INPUT" ? (el.type || "text").toLowerCase() : el.tagName.toLowerCase();
      if (kind === "select") { fire(el, "input"); fire(el, "change"); operated.push("change:select"); }
      else if (kind === "checkbox" || kind === "radio") { el.click(); operated.push("click:" + kind); }
    });
    controls.forEach(function (el) {
      var kind = el.tagName === "INPUT" ? (el.type || "text").toLowerCase() : el.tagName.toLowerCase();
      if (kind === "button" || kind === "submit") { el.click(); operated.push("click:" + kind); }
    });
    setTimeout(function () {
      document.documentElement.setAttribute("__PROBE__", JSON.stringify(
        { before: before, after: texts(), operated: operated, errors: errors }));
    }, 500);
  });
})();
</script>
""".replace("__RESULT__", ATTR_RESULT).replace("__ACTION__", ATTR_ACTION).replace("__PROBE__", PROBE_ATTRIBUTE)


def find_browsers(explicit: str = "", environ: Any = None, home: Path | None = None) -> list[str]:
    """Every Chromium that could run headless, best first: the given path or $GOV_OUTPUT_UI_BROWSER alone when
    one is set (never a silent substitute), else what PATH has, then a Playwright cache."""
    environ = os.environ if environ is None else environ
    for candidate in (explicit, environ.get(BROWSER_ENV, "")):
        if candidate:
            return [candidate] if os.path.isfile(candidate) and os.access(candidate, os.X_OK) else []
    found: list[str] = []
    for name in _BROWSER_NAMES:
        path = shutil.which(name, path=environ.get("PATH"))
        if path and os.path.realpath(path) not in [os.path.realpath(p) for p in found]:
            found.append(path)
    home = Path.home() if home is None else home
    for cache in _CACHES:
        shells = sorted((home / cache).glob("chromium_headless_shell-*/*/chrome-headless-shell"))
        if shells:
            found.append(str(shells[-1]))
    return found


def find_browser(explicit: str = "", environ: Any = None, home: Path | None = None) -> str | None:
    found = find_browsers(explicit, environ, home)
    return found[0] if found else None


class _Probe(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.value: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "html" and self.value is None:
            self.value = dict(attrs).get(PROBE_ATTRIBUTE)


def read_probe(dom: str) -> dict[str, Any] | None:
    """What the probe recorded in the dumped DOM, None when it never finished."""
    parser = _Probe()
    parser.feed(dom)
    try:
        data = json.loads(parser.value) if parser.value else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def judge(probe: dict[str, Any] | None) -> list[str]:
    """Why the interaction did not show a result ([] = it did)."""
    if probe is None:
        return ["ページの読み込みが終わりませんでした（プローブの記録がありません）"]
    problems = []
    before, after = probe.get("before") or [], probe.get("after") or []
    if probe.get("errors"):
        problems.append("スクリプトのエラー: " + "; ".join(str(e)[:120] for e in probe["errors"][:3]))
    if not probe.get("operated"):
        problems.append(f"操作できる {ATTR_ACTION} の要素がありません")
    if not after:
        problems.append(f"{ATTR_RESULT} の要素がありません")
    elif any(before):
        problems.append(f"{ATTR_RESULT} の要素に、操作の前から内容があります")
    elif not any(after):
        problems.append(f"操作しても {ATTR_RESULT} の要素が空のままです")
    return problems


def declares_screen(app_dir: str | os.PathLike[str]) -> bool:
    """True when the app's manifest lists a capability (then gov_output requires the operable screen).
    An unreadable manifest counts as declared: the static rules report it, nothing is waved through."""
    try:
        with open(os.path.join(os.fspath(app_dir), MANIFEST_FILE), "rb") as handle:
            return bool(listed_capabilities(parse_manifest(handle.read(200_000))))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True


def static_problems(app_dir: str | os.PathLike[str]) -> list[str]:
    """Why this app may not be executed: the fixed tests and the static screen rules, read-only."""
    found, _ = run_fixed_checks(os.fspath(app_dir), node="")
    return [str(f) for f in found] + tree_findings(app_dir)


def browser_command(browser: str, profile: Path, url: str) -> list[str]:
    return [
        browser, "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        "--disable-extensions", "--disable-sync", "--disable-background-networking", "--disable-component-update",
        "--disable-crash-reporter", f"--crash-dumps-dir={profile.parent / 'crashes'}",
        "--host-resolver-rules=MAP * ~NOTFOUND",  # no host name resolves
        f"--proxy-server={DEAD_PROXY}", "--proxy-bypass-list=<-loopback>",  # literal addresses and loopback go nowhere too
        "--webrtc-ip-handling-policy=disable_non_proxied_udp", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        f"--user-data-dir={profile}", "--virtual-time-budget=5000", "--dump-dom", url,
    ]


def browser_said(stderr: str) -> str:
    """The lines of a failed browser's stderr that say why (its FATAL/ERROR lines, else the first lines), short.
    Stack frames and register dumps are left out."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    telling = [line for line in lines if "FATAL" in line or "ERROR" in line or "sandbox" in line.lower()]
    return " | ".join(line[:300] for line in (telling or lines)[:4]) or "（出力なし）"


def run_any(app_dir: str | os.PathLike[str], browsers: list[str]) -> tuple[list[str], dict[str, Any] | None]:
    """run() with the first of `browsers` that starts. Raises BrowserUnavailable, naming each failure, when none does."""
    failures = []
    for browser in browsers:
        try:
            return run(app_dir, browser)
        except BrowserUnavailable as error:
            failures.append(str(error))
    raise BrowserUnavailable(("; ".join(failures) or "Chromium が見つかりません") + "。" + SUPPLY_HINT)


def run(app_dir: str | os.PathLike[str], browser: str) -> tuple[list[str], dict[str, Any] | None]:
    """(problems, probe) for one app directory. The directory itself is only read.

    Raises BrowserUnavailable when the browser did not produce a page: that is "not run", never a verdict."""
    source = Path(app_dir)
    blocked = static_problems(source)
    if blocked:
        return ["静的な検査に合格していないため、ブラウザでは実行しません", *blocked[:10]], None
    return _operate(source, browser)


def doctor(browsers: list[str]) -> list[tuple[str, str]]:
    """(browser, "" when it works else why not) for each: every one opens this module's own one-button page."""
    out = []
    with tempfile.TemporaryDirectory(prefix="gov-output-ui-canary-") as tmp:
        (Path(tmp) / SCREEN_FILE).write_text(CANARY, encoding="utf-8")
        for browser in browsers:
            try:
                problems, _ = _operate(Path(tmp), browser)
                out.append((browser, "; ".join(problems)))
            except BrowserUnavailable as error:
                out.append((browser, str(error)))
    return out


def _operate(source: Path, browser: str) -> tuple[list[str], dict[str, Any] | None]:
    with tempfile.TemporaryDirectory(prefix="gov-output-ui-") as tmp:
        copy = Path(tmp) / "app"
        shutil.copytree(source, copy, symlinks=False, ignore_dangling_symlinks=True)
        page = copy / SCREEN_FILE
        page.write_text(page.read_text(encoding="utf-8") + PROBE, encoding="utf-8")
        home = Path(tmp) / "home"
        home.mkdir()
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
               "XDG_CACHE_HOME": str(home / ".cache"), "TMPDIR": tmp}
        try:
            proc = subprocess.run(browser_command(browser, Path(tmp) / "profile", page.as_uri()), capture_output=True,
                                  text=True, timeout=TIMEOUT_SECONDS, env=env, cwd=tmp)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise BrowserUnavailable(f"ブラウザを実行できませんでした: {type(error).__name__}") from None
    if proc.returncode != 0:
        raise BrowserUnavailable(f"{os.path.basename(browser)} が終了コード {proc.returncode} で終わりました: "
                                 + browser_said(proc.stderr))
    probe = read_probe(proc.stdout)
    return judge(probe), probe


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m runner.gov_output_ui", description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--app", default="app", help="確かめる app ディレクトリ")
    parser.add_argument("--browser", default="", help=f"Chromium の実行ファイル（既定: ${BROWSER_ENV}、PATH、Playwright のキャッシュ）")
    parser.add_argument("--required", action="store_true", help="検査の関門として使う: 未実行（ブラウザがない・起動しない）を失敗にする")
    parser.add_argument("--doctor", action="store_true", help="見つかったブラウザが使えるかを、内蔵の 1 ボタンの画面で確かめる（app は開かない）")
    args = parser.parse_args(argv)
    if args.doctor:
        results = doctor(find_browsers(args.browser))
        for browser, why in results:
            print(("OK   " if not why else "NG   ") + browser + (f": {why}" if why else ""))
        usable = any(not why for _, why in results)
        if not usable:
            print("使えるブラウザがありません。" + SUPPLY_HINT, file=sys.stderr)
        return 0 if usable else 2

    def report(status: str, problems: list[str], probe: dict[str, Any] | None = None) -> None:
        print(json.dumps({"app": args.app, "status": status, "problems": problems, "probe": probe}, ensure_ascii=False, indent=1))

    if not declares_screen(args.app):
        report("not-declared", [])  # no government capability in app/: no screen is required, nothing to operate
        return 0
    not_run = ""
    try:
        problems, probe = run_any(args.app, find_browsers(args.browser))
    except BrowserUnavailable as error:
        not_run = str(error)
    if not_run:
        report("not-run", [not_run])
        print("NOT RUN: " + not_run + "（合格ではありません）", file=sys.stderr)
        return 1 if args.required else 2
    report("failed" if problems else "passed", problems, probe)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
