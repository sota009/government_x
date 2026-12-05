#!/usr/bin/env python3
"""Playwright checks and screenshots for intake UI."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import threading
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from intake.server import make_server
from intake.service import IntakeService
from intake.store import Store
from intake.tests.helpers import FakeFormatter, FakeIssueClient, SAMPLE_REQUEST

ARTIFACTS = Path("/opt/cursor/artifacts")


def start_server() -> tuple[object, int]:
    tmp = tempfile.mkdtemp()
    svc = IntakeService(FakeFormatter(), FakeIssueClient(), Store(tmp), "github:example-org/example-repo")
    server = make_server(svc, 0, dry_run=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def api_submit(port: int) -> dict:
    conn = HTTPConnection("127.0.0.1", port, timeout=10)
    payload = json.dumps({"text": SAMPLE_REQUEST, "public_ok": True}).encode()
    headers = {
        "Content-Type": "application/json",
        "X-Intake-Request": "1",
        "Origin": f"http://127.0.0.1:{port}",
        "Host": f"127.0.0.1:{port}",
    }
    conn.request("POST", "/api/submit", payload, headers)
    res = conn.getresponse()
    body = res.read().decode()
    conn.close()
    return json.loads(body)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshot-dir", type=Path, default=None)
    args = parser.parse_args()
    if args.screenshot_dir is None:  # ARTIFACTS exists only on the machine that recorded the baseline
        args.screenshot_dir = ARTIFACTS / "intake-ui" if ARTIFACTS.is_dir() else Path(tempfile.mkdtemp()) / "intake-ui"
    args.screenshot_dir.mkdir(parents=True, exist_ok=True)

    from playwright.sync_api import sync_playwright

    server, port = start_server()
    base = f"http://127.0.0.1:{port}/"
    errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width, name in ((1440, "desktop-1440"), (390, "mobile-390")):
            page = browser.new_page(viewport={"width": width, "height": 900 if width > 390 else 844})
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector("#text")
            overflow = page.evaluate(
                """() => ({
              bad: document.documentElement.scrollWidth > document.documentElement.clientWidth + 2
            })"""
            )
            if overflow["bad"]:
                errors.append(f"{name}: horizontal overflow")
            shot = args.screenshot_dir / f"intake-{name}.png"
            page.screenshot(path=str(shot), full_page=True)

        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.goto(base, wait_until="networkidle")
        page.keyboard.press("Control+k")
        page.wait_for_timeout(500)
        box = page.locator("#cpPalBox")
        if "on" not in (box.get_attribute("class") or ""):
            errors.append("Command palette did not open with Control+K")
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
        if "on" in (box.get_attribute("class") or ""):
            errors.append("Escape did not close command palette")
        page.locator("#public_ok").check()
        page.locator("#sample").click()
        page.locator("#submit").click()
        page.wait_for_selector("#result:not([hidden])", timeout=8000)
        # After a submission only the state and the link slot remain; the draft is not shown.
        if page.locator("#result_text").inner_text().strip() != "ドライラン完了・GitHubには未送信":
            errors.append("result text is not the dry-run state")
        if page.locator("#preview").is_visible():
            errors.append("draft is still shown after the issue was created")
        if page.locator("h1").inner_text().strip() != "アプリへの要求":
            errors.append("heading is not アプリへの要求")
        browser.close()

    server.shutdown()
    server.server_close()

    baseline_path = ARTIFACTS / "intake_baseline.json"
    if baseline_path.exists():
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        server2, port2 = start_server()
        fresh = api_submit(port2)
        server2.shutdown()
        server2.server_close()
        diff_path = args.screenshot_dir / "submission-output-diff.txt"
        new_cmp = json.dumps(
            {"issue": fresh.get("issue"), "body": fresh.get("body"), "keys": sorted(fresh.keys())},
            ensure_ascii=False,
            indent=2,
        )
        old_cmp = json.dumps(
            {
                "issue": baseline["submit"].get("issue"),
                "body": baseline["body"],
                "keys": baseline.get("format_keys"),
            },
            ensure_ascii=False,
            indent=2,
        )
        proc = subprocess.run(["diff", "-u"], input=old_cmp, capture_output=True, text=True)
        # diff -u needs two files; write both and diff
        old_f = args.screenshot_dir / "submission-baseline.json"
        new_f = args.screenshot_dir / "submission-new.json"
        old_f.write_text(old_cmp, encoding="utf-8")
        new_f.write_text(new_cmp, encoding="utf-8")
        diff_out = subprocess.run(["diff", "-u", str(old_f), str(new_f)], capture_output=True, text=True)
        diff_path.write_text(diff_out.stdout or "(no differences)\n", encoding="utf-8")
        if fresh.get("body") != baseline["body"]:
            errors.append("issue body changed for SAMPLE_REQUEST")
        if fresh.get("issue") != baseline["submit"].get("issue"):
            errors.append("issue metadata changed for SAMPLE_REQUEST")
    else:
        print("note: no baseline at", baseline_path, "- submission comparison skipped")

    if errors:
        print("FAIL", *errors, sep="\n")
        return 1
    print("ok intake UI verify", args.screenshot_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())