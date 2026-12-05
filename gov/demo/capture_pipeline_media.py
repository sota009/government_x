#!/usr/bin/env python3
"""Capture pipeline loop frames and a short webm for the develop view."""
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "screenshots"
URL = "http://127.0.0.1:8765/dashboard.html"
VP_W, VP_H = 1440, 900


def main() -> int:
    from playwright.sync_api import sync_playwright

    OUT.mkdir(parents=True, exist_ok=True)
    paths = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(
            record_video_dir=str(OUT),
            record_video_size={"width": VP_W, "height": VP_H},
            viewport={"width": VP_W, "height": VP_H},
        )
        page = context.new_page()
        page.goto(URL, wait_until="networkidle")
        page.wait_for_selector("#content:not([hidden])", timeout=15000)
        page.evaluate("document.querySelector('[data-view=develop]')?.click()")
        page.wait_for_timeout(400)
        page.locator('[data-run-id="run_ward_office_procedures"]').click()
        page.wait_for_timeout(300)

        develop = page.locator('[data-view-panel="develop"]')
        scrub = page.locator("[data-replay-scrub]")

        shots = (
            ("pipeline-overview-1440.png", "12"),
            ("pipeline-design-loop.png", "5"),
            ("pipeline-ci-loop.png", "19"),
        )
        for name, step in shots:
            scrub.fill(step)
            page.wait_for_timeout(500)
            drawer = page.locator("#explainDrawer")
            if drawer.get_attribute("aria-hidden") == "false":
                page.locator("#explainClose").click()
                page.wait_for_timeout(150)
            page.keyboard.press("Escape")
            page.wait_for_timeout(100)
            pth = OUT / name
            page.screenshot(path=str(pth), full_page=False)
            paths.append(pth)

        for step in range(0, 26, 2):
            scrub.fill(str(step))
            page.wait_for_timeout(280)
        page.wait_for_timeout(400)

        mobile = OUT / "pipeline-develop-mobile-390.png"
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(300)
        page.screenshot(path=str(mobile), full_page=True)
        paths.append(mobile)
        context.close()
        browser.close()

    videos = sorted(OUT.glob("*.webm"), key=lambda p: p.stat().st_mtime, reverse=True)
    if videos:
        dest = OUT / "pipeline-replay-loop.webm"
        videos[0].rename(dest)
        paths.append(dest)
        print("video", dest)
    print("ok", *paths)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())