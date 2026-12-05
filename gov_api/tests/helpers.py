"""Start gov_api/worker.mjs on a real SQLite file and talk MCP to it over HTTP."""
from __future__ import annotations

import json
import os
import secrets
import signal
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

GOV_API = Path(__file__).resolve().parent.parent
ROOT = GOV_API.parent
SERVE = GOV_API / "local" / "serve.mjs"
SMOKE = GOV_API / "smoke.mjs"
MIGRATIONS = GOV_API / "migrations"
ENV_NAMES = ("SERVICE_CONFIG", "RELEASE_SHA", "GOV_DEMO_AGENT_TOKEN_A", "GOV_DEMO_AGENT_TOKEN_B")
FULL_CONFIG = '{"version":1,"procedures":["move-in","childbirth"]}'
SHA = "0123456789abcdef0123456789abcdef01234567"
UNSET = object()


def new_token() -> str:
    return secrets.token_urlsafe(48)


def clean_env(**overrides) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ENV_NAMES and k != "GOV_API_URL"}
    env["PYTHON"] = sys.executable
    env.update({k: v for k, v in overrides.items() if v is not UNSET})
    return env


class LocalWorker:
    """One Node process serving the Worker; several may share one database file."""

    def __init__(self, db_file, *, config=FULL_CONFIG, sha=SHA, token_a=None, token_b=None, migrate=True):
        self.db_file = str(db_file)
        self.token_a = new_token() if token_a is None else token_a
        self.token_b = new_token() if token_b is None else token_b
        self.env = clean_env(SERVICE_CONFIG=config, RELEASE_SHA=sha,
                             GOV_DEMO_AGENT_TOKEN_A=self.token_a, GOV_DEMO_AGENT_TOKEN_B=self.token_b)
        self.migrate = migrate
        self.proc = None
        self.url = ""

    def start(self):
        cmd = ["node", str(SERVE), "--db", self.db_file] + ([] if self.migrate else ["--no-migrate"])
        self.proc = subprocess.Popen(cmd, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("local worker did not start: " + self.proc.stderr.read()[-2000:])
        self.url = f"http://127.0.0.1:{json.loads(line)['listening']}"
        return self

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if self.proc:
            self.proc.stdout.close()
            self.proc.stderr.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


def http(url, *, method="GET", token=None, body=None, headers=None):
    """Returns (status, headers, text). Never follows redirects."""
    req = urllib.request.Request(url, method=method, data=body)
    if body is not None:
        req.add_header("content-type", "application/json")
    if token is not None:
        req.add_header("authorization", f"Bearer {token}")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            return res.status, dict(res.headers), res.read().decode("utf-8")
    except urllib.error.HTTPError as err:
        with err:
            return err.code, dict(err.headers), err.read().decode("utf-8")


def rpc(url, token, method, params=None, *, msg_id=1):
    message = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        message["params"] = params
    status, _, text = http(url + "/mcp", method="POST", token=token, body=json.dumps(message).encode())
    return status, json.loads(text) if text else None


def call(url, token, tool, args=None):
    """Call a tool. Returns (ok, payload); payload is the error object when ok is False."""
    status, reply = rpc(url, token, "tools/call", {"name": tool, "arguments": args or {}})
    if status != 200 or "result" not in reply:
        raise AssertionError(f"{tool}: HTTP {status} {reply}")
    result = reply["result"]
    payload = json.loads(result["content"][0]["text"])
    if payload != result["structuredContent"]:
        raise AssertionError("text content and structuredContent differ")
    return (False, payload["error"]) if result["isError"] else (True, payload)


def run_smoke(url, *, sha=SHA, token_a=UNSET, token_b=UNSET, config=UNSET):
    env = clean_env(GOV_API_URL=url, RELEASE_SHA=sha, GOV_DEMO_AGENT_TOKEN_A=token_a,
                    GOV_DEMO_AGENT_TOKEN_B=token_b, SERVICE_CONFIG=config)
    return subprocess.run(["node", str(SMOKE)], env=env, capture_output=True, text=True, timeout=120)
