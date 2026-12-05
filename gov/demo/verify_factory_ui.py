#!/usr/bin/env python3
"""Playwright smoke checks for factory UI (390px, drawer, palette)."""
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765/dashboard.html"


def main() -> int:
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.goto(URL, wait_until="networkidle")
        page.wait_for_selector("#content:not([hidden])", timeout=15000)
        rail = page.locator("#appRail")
        if not rail.is_visible():
            page.locator("#railToggle").click()
            page.wait_for_timeout(300)
        page.evaluate("document.querySelector('[data-view=overview]')?.click()")
        page.wait_for_timeout(300)
        page.wait_for_selector("#cpPalRes .cp-pal-head", timeout=15000)
        overflow = page.evaluate(
            """() => {
              const w = document.documentElement.scrollWidth;
              const c = document.documentElement.clientWidth;
              return { scrollWidth: w, clientWidth: c, bad: w > c + 2 };
            }"""
        )
        if overflow.get("bad"):
            errors.append(f"horizontal overflow {overflow}")

        page.locator("button.btn-explain").first.click()
        page.wait_for_timeout(400)
        if page.locator("#explainDrawer").get_attribute("aria-hidden") != "false":
            errors.append("explain drawer did not open")
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        if page.locator("#explainDrawer").get_attribute("aria-hidden") != "true":
            errors.append("Escape did not close explain drawer")

        page.keyboard.press("Control+k")
        page.wait_for_timeout(400)
        first = page.locator("#cpPalRes li").first.inner_text()
        if "needs attention" not in first.lower():
            errors.append(f"palette first row not Needs attention: {first!r}")

        browser.close()

    if errors:
        print("FAIL", *errors, sep="\n")
        return 1
    print("ok factory UI checks (390px overflow, Escape, palette header)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())