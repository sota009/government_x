#!/usr/bin/env python3
"""Capture pipeline loop frames and a short webm for the develop view."""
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
        context = browser.new_context(record_video_dir=str(OUT), record_video_size={"width": 1280, "height": 720})
        page = context.new_page()
        page.set_viewport_size({"width": 1280, "height": 900})
        page.goto(URL, wait_until="networkidle")
        page.wait_for_selector("#content:not([hidden])", timeout=15000)
        page.evaluate("document.querySelector('[data-view=develop]')?.click()")
        page.wait_for_timeout(400)
        page.locator('[data-run-id="run_ward_office_procedures"]').click()
        page.wait_for_timeout(300)

        for i, name in enumerate(
            ("pipeline-design-loop.png", "pipeline-gov-check.png", "pipeline-ci-loop.png")
        ):
            scrub = page.locator("[data-replay-scrub]")
            if i == 0:
                scrub.fill("4")
            elif i == 1:
                scrub.fill("10")
            else:
                scrub.fill("18")
            page.wait_for_timeout(450)
            pth = OUT / name
            page.locator("#pipelineRoot").screenshot(path=str(pth))
            paths.append(pth)

        scrub = page.locator("[data-replay-scrub]")
        for step in range(0, 22, 2):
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