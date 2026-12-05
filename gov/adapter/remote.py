from __future__ import annotations

import json
import os
import shutil
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from .mapping import get_by_path, map_event


def _auth_headers(cfg: dict) -> dict[str, str]:
    env_name = (cfg.get("remote") or {}).get("auth_header_env")
    if not env_name:
        return {}
    val = os.environ.get(env_name)
    if not val:
        return {}
    if val.lower().startswith("bearer ") or val.lower().startswith("basic "):
        return {"Authorization": val}
    return {"Authorization": f"Bearer {val}"}


def fetch_text(url: str, headers: dict[str, str], timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fetch_json(url: str, headers: dict[str, str]) -> Any:
    return json.loads(fetch_text(url, headers))


def post_json(url: str, body: dict, headers: dict[str, str]) -> tuple[int, str]:
    data = json.dumps(body).encode("utf-8")
    hdrs = {**headers, "Content-Type": "application/json"}
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")


def _base_url(url: str) -> str:
    if not url.endswith("/"):
        return url + "/"
    return url


def materialize_from_url(base_url: str, dest: Path, config: dict) -> list[str]:
    """Download remote app artifacts into dest (canonical layout). Returns errors."""
    errors: list[str] = []
    rcfg = config.get("remote") or {}
    headers = _auth_headers(config)
    root = _base_url(base_url)
    prefix = rcfg.get("base_path", "").strip("/")
    if prefix:
        root = urljoin(root, prefix + "/")

    dest.mkdir(parents=True, exist_ok=True)

    mpath = rcfg.get("manifest_path", "/.well-known/gov-manifest.json")
    manifest_url = urljoin(root, mpath.lstrip("/"))
    try:
        raw = fetch_json(manifest_url, headers)
        pointer = rcfg.get("manifest_json_pointer")
        if pointer:
            raw = get_by_path(raw, pointer)
        if not isinstance(raw, dict):
            errors.append("manifest is not a JSON object")
        else:
            (dest / "gov-manifest.json").write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    except Exception as e:
        errors.append(f"manifest fetch failed: {e}")

    logs_url = rcfg.get("logs_url")
    if logs_url is not None and logs_url != "":
        try:
            text = fetch_text(urljoin(root, logs_url.lstrip("/")), headers)
            logs_dir = dest / "logs"
            logs_dir.mkdir(exist_ok=True)
            (logs_dir / "events.jsonl").write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        except Exception as e:
            errors.append(f"logs fetch failed: {e}")

    lcfg = config.get("logs") or {}
    field_map = lcfg.get("field_map") or {}
    value_aliases = lcfg.get("value_aliases") or {}
    telemetry_url = rcfg.get("telemetry_url")
    if telemetry_url:
        try:
            arr = fetch_json(urljoin(root, telemetry_url.lstrip("/")), headers)
            if isinstance(arr, list):
                lines = []
                for obj in arr:
                    if isinstance(obj, dict):
                        lines.append(json.dumps(map_event(obj, field_map, value_aliases), separators=(",", ":")))
                (dest / "logs").mkdir(exist_ok=True)
                (dest / "logs" / "events.jsonl").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        except Exception as e:
            errors.append(f"telemetry fetch failed: {e}")

    acc_url = rcfg.get("accountability_index_url")
    if acc_url:
        try:
            idx = fetch_json(urljoin(root, acc_url.lstrip("/")), headers)
            acc_dir = dest / "accountability"
            acc_dir.mkdir(exist_ok=True)
            paths = idx if isinstance(idx, list) else idx.get("records") or []
            for rel in paths:
                if not isinstance(rel, str):
                    continue
                doc = fetch_json(urljoin(root, rel.lstrip("/")), headers)
                name = Path(rel).name
                (acc_dir / name).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        except Exception as e:
            errors.append(f"accountability fetch failed: {e}")

    static_map: dict[str, str] = rcfg.get("static_files") or {}
    for local_name, remote_path in static_map.items():
        try:
            text = fetch_text(urljoin(root, remote_path.lstrip("/")), headers)
            out = dest / local_name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
        except Exception as e:
            errors.append(f"static {local_name}: {e}")

    export_dir = rcfg.get("local_export_dir")
    if export_dir:
        src = Path(export_dir)
        if not src.is_dir():
            cand = Path.cwd() / export_dir
            if cand.is_dir():
                src = cand
        if src.is_dir():

            def _copy_file(path: Path) -> None:
                rel = path.relative_to(src)
                if rel.parts[:1] == ("logs",):
                    return
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)

            for pattern in config.get("preserve_globs") or []:
                for path in src.glob(pattern):
                    if path.is_file():
                        _copy_file(path)
                    elif path.is_dir():
                        for f in path.rglob("*"):
                            if f.is_file():
                                _copy_file(f)
        else:
            errors.append(f"local_export_dir missing: {src}")

    return errors