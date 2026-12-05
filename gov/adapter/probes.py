from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

_GATES = Path(__file__).resolve().parents[1] / "gates"
if str(_GATES) not in sys.path:
    sys.path.insert(0, str(_GATES))

from gate.result import Finding

from .remote import _auth_headers, fetch_json, fetch_text, post_json, _base_url


def _scan_line(path, lineno, line):
    from gate.g1_pii import scan_line

    return scan_line(path, lineno, line)


def _probe_root(base_url: str, cfg: dict) -> str:
    rcfg = cfg.get("remote") or {}
    root = _base_url(base_url)
    prefix = rcfg.get("base_path", "").strip("/")
    if prefix:
        root = urljoin(root, prefix + "/")
    return root


def probe_g1_http(base_url: str, cfg: dict) -> list[Finding]:
    rcfg = cfg.get("remote") or {}
    headers = _auth_headers(cfg)
    root = _probe_root(base_url, cfg)
    findings: list[Finding] = []
    for path in rcfg.get("pii_sample_paths") or []:
        url = urljoin(root, path.lstrip("/"))
        try:
            body = fetch_text(url, headers)
        except Exception as e:
            findings.append(Finding(url, 0, "probe_error", f"PII sample fetch failed: {e}"))
            continue
        for n, line in enumerate(body.splitlines(), 1):
            findings.extend(_scan_line(url, n, line))
    return findings


def probe_g8_agent(base_url: str, cfg: dict, manifest: dict | None) -> list[Finding]:
    rcfg = cfg.get("remote") or {}
    headers = _auth_headers(cfg)
    root = _probe_root(base_url, cfg)
    findings: list[Finding] = []

    tools_url = rcfg.get("agent_tools_url")
    tools_doc: dict[str, Any] | None = None
    if tools_url:
        url = urljoin(root, tools_url.lstrip("/"))
        try:
            tools_doc = fetch_json(url, headers)
        except Exception as e:
            findings.append(Finding(url, 0, "probe_error", f"agent tools fetch failed: {e}"))

    declared = {}
    if manifest:
        ai = manifest.get("agent_interface") or {}
        for t in ai.get("tools") or []:
            if isinstance(t, dict) and t.get("name"):
                declared[str(t["name"])] = t

    if tools_doc and isinstance(tools_doc, dict):
        for t in tools_doc.get("tools") or []:
            if not isinstance(t, dict):
                continue
            name = t.get("name")
            if name in declared and t.get("writes") and not t.get("requires_human_confirmation"):
                findings.append(
                    Finding(
                        str(tools_url),
                        0,
                        "writes_without_confirmation",
                        f"live tool '{name}' has writes without human confirmation",
                    )
                )

    submit_url = rcfg.get("agent_submit_probe_url")
    if submit_url:
        url = urljoin(root, submit_url.lstrip("/"))
        probe_headers = dict(headers)
        probe_headers.pop("X-Human-Confirmed", None)
        code, body = post_json(url, {"dry_run": True, "tool": "submit_application"}, probe_headers)
        if code < 400:
            findings.append(
                Finding(
                    url,
                    0,
                    "write_without_confirmation",
                    f"dry-run submit accepted without confirmation (HTTP {code})",
                )
            )
    return findings