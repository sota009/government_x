#!/usr/bin/env python3
"""Real-browser regression for the "What happened" explain drawer (#88).

Serves gov/demo on a free local port and drives Chromium through Playwright.
The closed drawer must be hidden by CSS keyed to aria-hidden, at every width,
with JS disabled, and under reduced motion. Open, Close, Escape, backdrop
click, and reopen must keep working.

Usage: python3 gov/demo/verify_explain_drawer.py [--root DIR]
Needs the playwright package and a Chromium it can launch.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent

DRAWER_STATE = """() => {
  const d = document.getElementById('explainDrawer');
  const p = d.querySelector('.explain-panel');
  return {
    aria: d.getAttribute('aria-hidden'),
    wrapVisibility: getComputedStyle(d).visibility,
    panelVisibility: getComputedStyle(p).visibility,
    bodyOpen: document.body.classList.contains('explain-open'),
  };
}"""

# A point inside the right edge of the viewport, where the closed panel
# used to peek out. Hit-testing must not land on the panel when closed.
EDGE_HIT = """() => {
  const el = document.elementFromPoint(window.innerWidth - 4, 200);
  return !!(el && el.closest('.explain-panel'));
}"""


class Failures:
    def __init__(self) -> None:
        self.items: list[str] = []

    def expect(self, cond: bool, label: str) -> None:
        print(("ok   " if cond else "FAIL ") + label)
        if not cond:
            self.items.append(label)


def assert_closed(page, fails: Failures, label: str) -> None:
    s = page.evaluate(DRAWER_STATE)
    fails.expect(
        s["aria"] == "true" and s["wrapVisibility"] == "hidden" and s["panelVisibility"] == "hidden",
        f"{label}: closed drawer is hidden {s}",
    )
    fails.expect(not s["bodyOpen"], f"{label}: body.explain-open is absent")
    fails.expect(not page.evaluate(EDGE_HIT), f"{label}: closed panel takes no hits at the right edge")


def assert_open(page, fails: Failures, label: str) -> None:
    s = page.evaluate(DRAWER_STATE)
    fails.expect(
        s["aria"] == "false" and s["wrapVisibility"] == "visible" and s["panelVisibility"] == "visible",
        f"{label}: open drawer is visible {s}",
    )
    fails.expect(s["bodyOpen"], f"{label}: body.explain-open is present")


def open_drawer(page) -> None:
    page.locator("button.btn-explain").first.click()
    page.wait_for_function("document.getElementById('explainDrawer').getAttribute('aria-hidden') === 'false'")
    page.wait_for_timeout(120)


def load_factory(page, url: str) -> None:
    page.goto(url, wait_until="networkidle")
    page.wait_for_selector("#content:not([hidden])", timeout=15000)
    page.evaluate("document.querySelector('[data-view=overview]')?.click()")
    page.wait_for_selector("button.btn-explain", timeout=15000)
    page.wait_for_timeout(200)


def run(root: Path) -> int:
    from playwright.sync_api import sync_playwright

    handler = functools.partial(_quiet_handler(), directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/dashboard.html"
    fails = Failures()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()

            # 1. Without JS, the first frame must already hide the drawer.
            ctx = browser.new_context(java_script_enabled=False, viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            page.goto(url, wait_until="domcontentloaded")
            s = page.evaluate(DRAWER_STATE)
            fails.expect(
                s["panelVisibility"] == "hidden" and s["wrapVisibility"] == "hidden",
                f"no-JS initial: drawer hidden by CSS alone {s}",
            )
            ctx.close()

            for width, reduce_motion in ((1440, "no-preference"), (360, "no-preference"), (1280, "reduce")):
                label = f"{width}px motion={reduce_motion}"
                ctx = browser.new_context(
                    viewport={"width": width, "height": 800},
                    reduced_motion=reduce_motion,
                )
                page = ctx.new_page()
                load_factory(page, url)

                # 2. Initial closed state with JS running.
                assert_closed(page, fails, f"{label} initial")

                # 3. Open, then Close button.
                open_drawer(page)
                assert_open(page, fails, f"{label} opened")
                page.click("#explainClose")
                page.wait_for_timeout(120)
                assert_closed(page, fails, f"{label} after Close")

                # 4. Reopen, then Escape.
                open_drawer(page)
                assert_open(page, fails, f"{label} reopened")
                page.keyboard.press("Escape")
                page.wait_for_timeout(120)
                assert_closed(page, fails, f"{label} after Escape")

                # 5. Reopen, then backdrop click. At narrow widths the full-width
                # panel covers the backdrop, so dispatch the click on the backdrop.
                open_drawer(page)
                assert_open(page, fails, f"{label} reopened for backdrop")
                if width > 440:
                    page.mouse.click(10, 400)
                else:
                    page.locator(".explain-backdrop").dispatch_event("click")
                page.wait_for_timeout(120)
                assert_closed(page, fails, f"{label} after backdrop click")

                # 6. Reopen once more to confirm the drawer stays functional.
                open_drawer(page)
                assert_open(page, fails, f"{label} reopened again")
                page.click("#explainClose")
                page.wait_for_timeout(120)
                assert_closed(page, fails, f"{label} final Close")
                ctx.close()

            browser.close()
    finally:
        server.shutdown()
        server.server_close()

    if fails.items:
        print(f"FAIL {len(fails.items)} check(s)")
        return 1
    print("ok explain drawer regression (no-JS, 1440/360px, reduced motion, Close, Escape, backdrop, reopen)")
    return 0


def _quiet_handler():
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format, *args):
            return

    return Quiet


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=HERE, help="directory holding dashboard.html")
    args = ap.parse_args()
    return run(args.root.resolve())


if __name__ == "__main__":
    sys.exit(main())
