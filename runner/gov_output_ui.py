"""Open a generated app in a real browser, operate it once, and see that a result appears.

    python3 -m runner.gov_output_ui --app app [--browser /path/to/chromium]

The static rules of runner/gov_output.py say that the screen has a control and
an empty result region. Only a browser can tell that using the control fills
the region. This is that check, for a person or a job that has Chromium:

  1. app/ is copied to a temporary directory; the copy's index.html gets a
     probe script appended (the files under test are never changed).
  2. Headless Chromium loads the copy from disk with every host name
     unresolvable, so nothing can be fetched.
  3. The probe uses each enabled `data-gov-action` control the way a resident
     would (a change on select/checkbox/radio, then a click on each button)
     and records the text of every `data-gov-result` region before and after.
  4. The run passes when no script error occurred and at least one region
     that was empty now has text.

Exit codes: 0 passed, 1 failed, 2 not run (no browser found). "Not run" is
not a pass. This executes generated JavaScript, which the runner's fixed
tests never do: run it only on an app that already passed them.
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

from .gov_output import ATTR_ACTION, ATTR_RESULT, SCREEN_FILE

PROBE_ATTRIBUTE = "data-gov-ui-probe"
BROWSER_ENV = "GOV_OUTPUT_UI_BROWSER"
_BROWSER_NAMES = ("chrome-headless-shell", "chromium", "chromium-browser", "google-chrome", "google-chrome-stable")
_CACHES = ("Library/Caches/ms-playwright", ".cache/ms-playwright")  # below the home directory
TIMEOUT_SECONDS = 60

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


def find_browser(explicit: str = "", environ: Any = None, home: Path | None = None) -> str | None:
    """A Chromium that can run headless: the given path, $GOV_OUTPUT_UI_BROWSER, PATH, then a Playwright cache."""
    environ = os.environ if environ is None else environ
    for candidate in (explicit, environ.get(BROWSER_ENV, "")):
        if candidate:
            return candidate if os.path.isfile(candidate) and os.access(candidate, os.X_OK) else None
    for name in _BROWSER_NAMES:
        found = shutil.which(name, path=environ.get("PATH"))
        if found:
            return found
    home = Path.home() if home is None else home
    for cache in _CACHES:
        shells = sorted((home / cache).glob("chromium_headless_shell-*/*/chrome-headless-shell"))
        if shells:
            return str(shells[-1])
    return None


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


def run(app_dir: str | os.PathLike[str], browser: str) -> tuple[list[str], dict[str, Any] | None]:
    """(problems, probe) for one app directory. The directory itself is only read."""
    source = Path(app_dir)
    if not (source / SCREEN_FILE).is_file():
        return [f"{SCREEN_FILE} がありません"], None
    with tempfile.TemporaryDirectory(prefix="gov-output-ui-") as tmp:
        copy = Path(tmp) / "app"
        shutil.copytree(source, copy, symlinks=False, ignore_dangling_symlinks=True)
        page = copy / SCREEN_FILE
        page.write_text(page.read_text(encoding="utf-8") + PROBE, encoding="utf-8")
        command = [
            browser, "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--host-resolver-rules=MAP * ~NOTFOUND",  # the page is local; no name resolves
            f"--user-data-dir={Path(tmp) / 'profile'}", "--virtual-time-budget=5000", "--dump-dom",
            page.as_uri(),
        ]
        try:
            proc = subprocess.run(command, capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
                                  env={"PATH": os.environ.get("PATH", ""), "HOME": tmp})
        except (OSError, subprocess.TimeoutExpired) as error:
            return [f"ブラウザを実行できませんでした: {type(error).__name__}"], None
    if proc.returncode != 0:
        return [f"ブラウザが終了コード {proc.returncode} で終わりました"], None
    probe = read_probe(proc.stdout)
    return judge(probe), probe


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m runner.gov_output_ui", description=__doc__.split("\n")[0])
    parser.add_argument("--app", default="app", help="確かめる app ディレクトリ")
    parser.add_argument("--browser", default="", help=f"Chromium の実行ファイル（既定: ${BROWSER_ENV}、PATH、Playwright のキャッシュ）")
    args = parser.parse_args(argv)
    browser = find_browser(args.browser)
    if browser is None:
        print("NOT RUN: Chromium が見つかりません。これは合格ではありません", file=sys.stderr)
        return 2
    problems, probe = run(args.app, browser)
    print(json.dumps({"app": args.app, "passed": not problems, "problems": problems, "probe": probe},
                     ensure_ascii=False, indent=1))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
