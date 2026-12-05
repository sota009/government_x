#!/usr/bin/env python3
"""Minimal fake dev deployments for adapter --url tests (stdlib only)."""
from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

TD = Path(__file__).resolve().parent
SHAPE_A_GOOD = TD / "shape_a" / "good"
SHAPE_A_BAD = TD / "shape_a" / "bad"
SHAPE_B_GOOD = TD / "shape_b" / "good"
SHAPE_B_BAD = TD / "shape_b" / "bad"


def _read_manifest_a(variant: Path) -> dict:
    return json.loads((variant / "gov-manifest.json").read_text())


def _read_logs_a(variant: Path) -> str:
    return (variant / "logs" / "events.jsonl").read_text()


def _read_manifest_b(variant: Path) -> dict:
    return json.loads((variant / "artifacts" / "build.json").read_text())


def _telemetry_b(variant: Path) -> list:
    return json.loads((variant / "output" / "run" / "telemetry.json").read_text())


def _agent_tools(manifest: dict, good: bool) -> dict:
    ai = manifest.get("agent_interface") or {}
    tools = ai.get("tools") or []
    out = []
    for t in tools:
        if not good and t.get("writes"):
            t = {**t, "requires_human_confirmation": False}
        out.append(t)
    return {"protocol": ai.get("protocol", "mcp"), "tools": out}


class Handler(BaseHTTPRequestHandler):
    server_version = "GovFakeDev/1.0"

    def log_message(self, fmt, *args):
        return

    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _app(self) -> tuple[str, Path, str]:
        path = urlparse(self.path).path.strip("/")
        parts = path.split("/")
        if len(parts) < 2 or parts[0] != "dev":
            return "", SHAPE_A_GOOD, "a"
        app = parts[1]
        shape = "b" if app.endswith("-b") else "a"
        root = {
            "good-a": SHAPE_A_GOOD,
            "bad-a": SHAPE_A_BAD,
            "good-b": SHAPE_B_GOOD,
            "bad-b": SHAPE_B_BAD,
        }.get(app, SHAPE_A_GOOD)
        return app, root, shape

    def do_GET(self):
        app, root, shape = self._app()
        path = urlparse(self.path).path
        good = app.startswith("good")

        if path.endswith("/.well-known/gov-manifest.json") and shape == "a":
            body = json.dumps(_read_manifest_a(root), indent=2).encode()
            return self._send(200, body)

        if path.endswith("/api/build.json") and shape == "b":
            body = json.dumps(_read_manifest_b(root), indent=2).encode()
            return self._send(200, body)

        if path.endswith("/api/audit/events.jsonl") and shape == "a":
            text = _read_logs_a(root)
            return self._send(200, text.encode(), "text/plain; charset=utf-8")

        if path.endswith("/api/telemetry.json") and shape == "b":
            body = json.dumps(_telemetry_b(root)).encode()
            return self._send(200, body)

        if path.endswith("/api/status"):
            if good:
                body = json.dumps({"status": "ok", "case_id": "c_001"}).encode()
            else:
                body = json.dumps({"status": "debug", "note": "ssn=123-45-6789"}).encode()
            return self._send(200, body)

        if path.endswith("/.well-known/agent-tools.json"):
            manifest = _read_manifest_a(root) if shape == "a" else _read_manifest_b(root)["deployment"]["gov_manifest"]
            body = json.dumps(_agent_tools(manifest, good)).encode()
            return self._send(200, body)

        self._send(404, b'{"error":"not found"}')

    def do_POST(self):
        app, _, _ = self._app()
        path = urlparse(self.path).path
        good = app.startswith("good")
        if path.endswith("/api/agent/submit"):
            if good and self.headers.get("X-Human-Confirmed") != "1":
                return self._send(403, b'{"error":"human confirmation required"}')
            if not good:
                return self._send(200, b'{"accepted":true,"dry_run":true}')
            return self._send(200, b'{"accepted":true}')
        self._send(404, b'{"error":"not found"}')


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=0)
    args = p.parse_args()
    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    host, port = httpd.server_address
    print(
        json.dumps({"base_url": f"http://{host}:{port}", "apps": ["good-a", "bad-a", "good-b", "bad-b"]}),
        flush=True,
    )
    httpd.serve_forever()


if __name__ == "__main__":
    main()