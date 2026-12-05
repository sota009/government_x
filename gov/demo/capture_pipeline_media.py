#!/usr/bin/env python3
"""Capture factory work board and operations screenshots (1440x900, Asia/Tokyo)."""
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
            timezone_id="Asia/Tokyo",
            locale="en-US",
            record_video_dir=str(OUT),
            record_video_size={"width": VP_W, "height": VP_H},
            viewport={"width": VP_W, "height": VP_H},
        )
        page = context.new_page()
        page.goto(URL, wait_until="networkidle")
        page.wait_for_selector("#content:not([hidden])", timeout=15000)
        page.evaluate("document.querySelector('[data-view=develop]')?.click()")
        page.wait_for_timeout(500)
        page.locator('[data-run-id="run_ward_office_live"]').click()
        page.wait_for_timeout(400)

        meta_path = HERE / "runs" / "run_ward_office_live.meta.json"
        capture_steps = {"overview": 10, "design_loop": 5, "ci_loop": 18, "session": 10, "replay_max": 25}
        if meta_path.is_file():
            import json

            capture_steps = json.loads(meta_path.read_text(encoding="utf-8")).get("capture", capture_steps)

        scrub = page.locator("[data-replay-scrub]")

        def snap(name: str, *, keep_session: bool = False) -> None:
            page.keyboard.press("Escape")
            page.wait_for_timeout(100)
            page.evaluate(
                """() => {
                  const d = document.getElementById('explainDrawer');
                  if (d?.getAttribute('aria-hidden') === 'false') {
                    document.getElementById('explainClose')?.click();
                  }
                }"""
            )
            page.wait_for_timeout(120)
            if not keep_session:
                page.evaluate("window.pipelineReplay?.dismissSession?.()")
                page.wait_for_timeout(120)
            pth = OUT / name
            page.screenshot(path=str(pth), full_page=False)
            paths.append(pth)

        steps = (
            ("board-overview.png", capture_steps.get("overview", 10)),
            ("board-design-loop.png", capture_steps.get("design_loop", 8)),
            ("board-ci-loop.png", capture_steps.get("ci_loop", 18)),
        )
        for name, step in steps:
            page.evaluate(f"window.pipelineReplay?.goToIndex({step}, true)")
            page.wait_for_timeout(400)
            snap(name)

        page.evaluate(f"window.pipelineReplay?.goToIndex({capture_steps.get('session', 10)}, true)")
        page.wait_for_timeout(300)
        page.evaluate("window.pipelineReplay?.openSession?.()")
        page.wait_for_timeout(700)
        snap("session-panel.png", keep_session=True)

        page.evaluate("document.querySelector('[data-view=operations]')?.click()")
        page.wait_for_timeout(400)
        snap("operations.png")

        replay_max = int(capture_steps.get("replay_max", 25))
        for step in range(0, replay_max + 1, 2):
            page.evaluate("document.querySelector('[data-view=develop]')?.click()")
            scrub.fill(str(step))
            page.wait_for_timeout(260)
        page.wait_for_timeout(350)

        page.set_viewport_size({"width": 390, "height": 844})
        page.evaluate("document.querySelector('[data-view=develop]')?.click()")
        page.evaluate("window.pipelineReplay?.dismissSession?.()")
        page.evaluate(
            """() => {
              const d = document.getElementById('explainDrawer');
              if (d?.getAttribute('aria-hidden') === 'false') document.getElementById('explainClose')?.click();
            }"""
        )
        page.wait_for_timeout(300)
        page.evaluate(f"window.pipelineReplay?.goToIndex({capture_steps.get('overview', 10)}, true)")
        page.wait_for_timeout(500)
        page.evaluate(
            """() => {
              const wrap = document.querySelector('[data-kanban-wrap]');
              const build = document.querySelector('[data-col=build]');
              if (wrap && build) wrap.scrollLeft = Math.max(0, build.offsetLeft - 4);
            }"""
        )
        page.wait_for_timeout(200)
        mobile = OUT / "mobile-390.png"
        page.screenshot(path=str(mobile), full_page=True)
        paths.append(mobile)
        context.close()
        browser.close()

    videos = sorted(OUT.glob("*.webm"), key=lambda p: p.stat().st_mtime, reverse=True)
    if videos:
        dest = OUT / "board-replay-loop.webm"
        videos[0].rename(dest)
        paths.append(dest)
        print("video", dest)
    print("ok", *paths)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())