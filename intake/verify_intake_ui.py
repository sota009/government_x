"""Playwright checks and screenshots for intake UI.

Nothing here reaches GitHub: the form talks to a local server whose issue client is the tests' stand-in."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from intake.server import make_server
from intake.service import IntakeService
from intake.store import Store
from intake.tests.helpers import SAMPLE_REQUEST, FakeFormatter, FakeIssueClient

ARTIFACTS = Path("/opt/cursor/artifacts")


def start_server() -> tuple[ThreadingHTTPServer, int, FakeIssueClient]:
    tmp = tempfile.mkdtemp()
    client = FakeIssueClient()  # records what would be created; no network, no credentials
    svc = IntakeService(
        FakeFormatter(),
        client,
        Store(Path(tmp)),
        "github:example-org/example-repo",
    )
    server = make_server(svc, 0, dry_run=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, client


def stop_server(server: ThreadingHTTPServer) -> None:
    server.shutdown()
    server.server_close()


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

    server, port, client = start_server()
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
        # After a submission only the state and the issue link remain; the draft is not shown.
        want = client.issues[0] if len(client.issues) == 1 else {"number": 0, "url": ""}
        link = page.locator("#result_link")
        shown = (page.locator("#result_text").inner_text().strip(), link.inner_text().strip(), link.get_attribute("href"))
        if shown != ("Created", f"Issue #{want['number']}", want["url"]):
            errors.append(f"result does not match the stand-in client's issue: {shown}")
        if page.locator("#preview").is_visible():
            errors.append("draft is still shown after the issue was created")
        if page.locator("h1").inner_text().strip() != "App request":
            errors.append("heading is not App request")
        page.locator("#submit").click()  # the same request again: no second issue, and it says so
        page.locator("#result_text").filter(has_text="Already created").wait_for(timeout=8000)  # the page's CSP forbids eval
        if len(client.issues) != 1:
            errors.append(f"expected exactly one created issue, got {len(client.issues)}")
        page.keyboard.press("Control+k")
        page.locator("#cpPalRes li[data-cmd='tpl-form']").click()
        if page.locator("#text").input_value() != "A form to request bulky waste collection":
            errors.append("command palette template did not fill the request")
        browser.close()

    stop_server(server)

    baseline_path = ARTIFACTS / "intake_baseline.json"
    if baseline_path.exists():
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        server2, port2, _ = start_server()
        fresh = api_submit(port2)
        stop_server(server2)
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
        old_f = args.screenshot_dir / "submission-baseline.json"
        new_f = args.screenshot_dir / "submission-new.json"
        old_f.write_text(old_cmp, encoding="utf-8")
        new_f.write_text(new_cmp, encoding="utf-8")
        diff_out = subprocess.run(
            ["diff", "-u", str(old_f), str(new_f)], check=False, capture_output=True, text=True
        )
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