#!/usr/bin/env python3
"""Playwright screenshots for Accountability view per audience."""
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "screenshots"


def main() -> int:
    from playwright.sync_api import sync_playwright

    OUT.mkdir(parents=True, exist_ok=True)
    url = "http://127.0.0.1:8765/dashboard.html"
    shots = [
        ("accountability-vendor.png", "vendor_internal", "inc_f6_resolved"),
        ("accountability-agency.png", "agency", "inc_f6_resolved"),
        ("accountability-public.png", "public", "inc_f6_resolved"),
        ("accountability-public-blocked-f7.png", "public", "inc_f7_leaky"),
    ]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(url, wait_until="networkidle")
        page.click('#viewNav button[data-view="accountability"]')
        page.wait_for_timeout(400)
        for name, aud, inc_id in shots:
            page.click(f'#accAudience button[data-audience="{aud}"]')
            page.wait_for_timeout(200)
            buttons = page.locator("#accIncidentList button")
            if inc_id == "inc_f7_leaky":
                buttons.nth(1).click()
            else:
                buttons.first.click()
            page.wait_for_timeout(500)
            page.screenshot(path=str(OUT / name), full_page=True)
        browser.close()
    print("ok", " ".join(str(OUT / n) for n, _, _ in shots))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())