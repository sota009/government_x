#!/usr/bin/env python3
"""Playwright shots for contextual Explain UI (gov/demo only)."""
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "screenshots"
URL = "http://127.0.0.1:8765/dashboard.html"


def main() -> int:
    from playwright.sync_api import sync_playwright

    OUT.mkdir(parents=True, exist_ok=True)
    paths = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(URL, wait_until="networkidle")
        page.wait_for_selector("#content:not([hidden])", timeout=15000)
        page.locator('button[data-view="overview"]').click()
        page.wait_for_timeout(400)
        page.locator('[data-run-id="run_ward_office_procedures"]').click()
        page.wait_for_timeout(400)
        cap_shot = OUT / "dashboard-capabilities-ward.png"
        page.locator("#capabilitiesPanel").screenshot(path=str(cap_shot))
        paths.append(cap_shot)
        page.wait_for_timeout(400)

        promo = OUT / "promotion-strip.png"
        page.locator("#promoStrip").screenshot(path=str(promo))
        paths.append(promo)

        mobile = OUT / "mobile-390.png"
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(300)
        page.screenshot(path=str(mobile), full_page=True)
        paths.append(mobile)
        page.set_viewport_size({"width": 1280, "height": 900})

        page.locator('button[data-view="factory-hub"]').click()
        page.wait_for_timeout(400)
        hub = OUT / "dashboard-factory-gov.png"
        page.screenshot(path=str(hub), full_page=True)
        paths.append(hub)

        page.locator('button[data-view="overview"]').click()
        page.wait_for_timeout(400)
        page.locator('[data-run-id="run_once_only_benefits"]').click()
        page.wait_for_timeout(400)
        name = "dashboard-overview.png"
        page.screenshot(path=str(OUT / name), full_page=True)
        paths.append(OUT / name)

        page.locator("#gateList .gate-row .btn-explain").first.click()
        page.wait_for_timeout(600)
        for aud, fname in [
            ("vendor_internal", "explain-panel-vendor.png"),
            ("agency", "explain-panel-agency.png"),
            ("public", "explain-panel-public.png"),
        ]:
            page.click(f'#explainAudience button[data-audience="{aud}"]')
            page.wait_for_timeout(400)
            page.screenshot(path=str(OUT / fname), full_page=False)
            paths.append(OUT / fname)

        page.click("#explainClose")
        page.wait_for_timeout(300)
        page.keyboard.press("Control+k")
        page.wait_for_timeout(400)
        page.fill("#cpPalInput", "FY2027")
        page.wait_for_timeout(300)
        pth = OUT / "command-palette-fy2027.png"
        page.screenshot(path=str(pth))
        paths.append(pth)

        page.keyboard.press("Escape")
        page.keyboard.press("Control+k")
        page.fill("#cpPalInput", "leaky public")
        page.wait_for_timeout(250)
        page.keyboard.press("Enter")
        page.wait_for_timeout(500)
        page.click('#explainAudience button[data-audience="public"]')
        page.wait_for_timeout(400)
        pth = OUT / "explain-public-blocked-f7.png"
        page.screenshot(path=str(pth), full_page=False)
        paths.append(pth)

        browser.close()
    for old in OUT.glob("accountability-*.png"):
        old.unlink(missing_ok=True)
    print("ok", " ".join(str(x) for x in paths))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())