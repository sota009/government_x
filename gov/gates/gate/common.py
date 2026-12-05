from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .result import Finding

DEFAULT_REUSE_MAX_AGE_DAYS = 90


def app_root(target: Path) -> Path:
    return target if target.is_dir() else target.parent


def parse_ts(value: str):
    if not value or not isinstance(value, str):
        return None
    s = value.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def load_manifest(root: Path) -> tuple[Optional[dict], list[Finding]]:
    path = root / "gov-manifest.json"
    if not path.is_file():
        return None, [Finding(str(path), 0, "missing_manifest", "gov-manifest.json not found")]
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        return None, [Finding(str(path), 0, "bad_manifest", f"invalid JSON: {e}")]
    if not isinstance(doc, dict):
        return None, [Finding(str(path), 0, "bad_manifest", "manifest must be a JSON object")]
    return doc, []


def read_jsonl_dir(logs_dir: Path) -> list[tuple[str, int, dict | None, str]]:
    """Return (path, lineno, obj, raw_line) for each non-empty line under logs_dir."""
    rows = []
    if not logs_dir.is_dir():
        return rows
    for path in sorted(logs_dir.glob("*.jsonl")):
        for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                obj = None
            rows.append((str(path), n, obj if isinstance(obj, dict) else None, raw))
    return rows


def field_spec(manifest: dict, name: str) -> dict:
    for f in manifest.get("data_fields") or []:
        if isinstance(f, dict) and f.get("name") == name:
            return f
    return {}


def consent_by_id(manifest: dict) -> dict[str, dict]:
    out = {}
    for c in manifest.get("consents") or []:
        if isinstance(c, dict) and c.get("id"):
            out[str(c["id"])] = c
    return out


def tools_by_name(manifest: dict) -> dict[str, dict]:
    ai = manifest.get("agent_interface") or {}
    out = {}
    for t in ai.get("tools") or []:
        if isinstance(t, dict) and t.get("name"):
            out[str(t["name"])] = t
    return out