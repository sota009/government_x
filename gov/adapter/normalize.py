from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import config_is_identity, load_config
from .mapping import (
    get_by_path,
    glob_files,
    load_json_file,
    load_yaml_file,
    map_event,
    parse_plain_line,
)


@dataclass
class CanonicalView:
    """In-memory canonical view for debugging and gate materialization."""

    source_root: Path
    root: Path
    manifest: dict | None
    log_events: list[tuple[str, int, dict]] = field(default_factory=list)
    pii_extra_paths: list[Path] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_root": str(self.source_root),
            "canonical_root": str(self.root),
            "manifest": self.manifest,
            "log_events": [{"path": p, "line": n, "event": e} for p, n, e in self.log_events],
            "pii_extra_paths": [str(p) for p in self.pii_extra_paths],
            "errors": self.errors,
        }


def _resolve_manifest(source: Path, cfg: dict) -> tuple[dict | None, list[str]]:
    errors: list[str] = []
    mcfg = cfg.get("manifest") or {}
    rel = mcfg.get("path", "gov-manifest.json")
    path = source / rel
    pointer = mcfg.get("json_pointer")

    if not path.is_file():
        default_rel = "gov-manifest.json"
        if rel == default_rel and pointer is None:
            return None, []
        return None, [f"manifest not found at {path}"]

    if path.suffix in (".yaml", ".yml"):
        try:
            doc = load_yaml_file(path)
        except Exception as e:
            return None, [f"invalid YAML manifest: {e}"]
        if pointer:
            doc = get_by_path(doc, pointer)
        if not isinstance(doc, dict):
            return None, ["manifest must be a mapping"]
        return doc, errors

    try:
        doc = load_json_file(path)
    except Exception as e:
        return None, [f"invalid JSON manifest wrapper: {e}"]
    if pointer:
        doc = get_by_path(doc, pointer)
    if not isinstance(doc, dict):
        return None, ["manifest must be a mapping"]
    return doc, errors


def _collect_log_events(source: Path, cfg: dict) -> tuple[list[tuple[str, int, dict]], list[str]]:
    errors: list[str] = []
    lcfg = cfg.get("logs") or {}
    sources = lcfg.get("sources") or [{"glob": "logs/*.jsonl", "format": "jsonl"}]
    field_map = lcfg.get("field_map") or {}
    value_aliases = lcfg.get("value_aliases") or {}
    events: list[tuple[str, int, dict]] = []

    for spec in sources:
        fmt = spec.get("format", "jsonl")
        pattern = spec.get("glob", "logs/*.jsonl")
        regex = spec.get("regex")
        for path in glob_files(source, pattern):
            rel = str(path.relative_to(source))
            if fmt == "jsonl":
                for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if not raw.strip():
                        continue
                    try:
                        obj = json.loads(raw)
                    except ValueError:
                        errors.append(f"{rel}:{n} not valid JSON")
                        continue
                    if isinstance(obj, dict):
                        events.append((rel, n, map_event(obj, field_map, value_aliases)))
            elif fmt == "json_array":
                try:
                    arr = load_json_file(path)
                except Exception as e:
                    errors.append(f"{rel}: {e}")
                    continue
                if not isinstance(arr, list):
                    errors.append(f"{rel}: json_array must be a list")
                    continue
                for n, obj in enumerate(arr, 1):
                    if isinstance(obj, dict):
                        events.append((rel, n, map_event(obj, field_map, value_aliases)))
            elif fmt == "plain":
                if not regex:
                    errors.append(f"{rel}: plain format requires regex")
                    continue
                for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if not raw.strip():
                        continue
                    obj = parse_plain_line(raw, regex)
                    if obj:
                        events.append((rel, n, map_event(obj, field_map, value_aliases)))
                    else:
                        # Keep raw line as pseudo-event for downstream; G1 scans file via copy
                        events.append((rel, n, {"_raw": raw}))
            else:
                errors.append(f"unknown log format {fmt!r} for {pattern}")
    return events, errors


def _pii_extra(source: Path, cfg: dict) -> list[Path]:
    paths: list[Path] = []
    for pattern in (cfg.get("pii_scan") or {}).get("extra_globs") or []:
        paths.extend(glob_files(source, pattern))
    return paths


def build_view(source: Path, config_path: Path | None = None) -> CanonicalView:
    source = source.resolve()
    cfg = load_config(config_path)
    manifest, m_err = _resolve_manifest(source, cfg)
    events, l_err = _collect_log_events(source, cfg)
    errors = m_err + l_err
    view = CanonicalView(
        source_root=source,
        root=source,
        manifest=manifest,
        log_events=events,
        pii_extra_paths=_pii_extra(source, cfg),
        errors=errors,
    )
    if config_is_identity(cfg) and not errors:
        return view
    return view


def materialize(source: Path, dest: Path, config_path: Path | None = None) -> tuple[Path, CanonicalView]:
    """Write canonical filesystem layout under dest; return (gate_target, view)."""
    source = source.resolve()
    cfg = load_config(config_path)
    view = build_view(source, config_path)

    if config_is_identity(cfg) and source.is_dir() and (source / "gov-manifest.json").is_file():
        # Identity: run gates on source unless explicit dest requested
        if dest == source or str(dest) == str(source):
            return source, view

    dest = dest.resolve()
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    if view.manifest is not None:
        (dest / "gov-manifest.json").write_text(
            json.dumps(view.manifest, indent=2) + "\n", encoding="utf-8"
        )
    elif view.errors:
        pass

    logs_dir = dest / "logs"
    logs_dir.mkdir(exist_ok=True)
    out_log = logs_dir / "events.jsonl"
    lines = [json.dumps(ev, separators=(",", ":")) for _, _, ev in view.log_events]
    out_log.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    accfg = cfg.get("accountability") or {}
    acc_rel = accfg.get("dir", "accountability")
    acc_src = source / acc_rel
    if acc_src.is_dir():
        shutil.copytree(acc_src, dest / "accountability")

    for pattern in cfg.get("preserve_globs") or []:
        for path in glob_files(source, pattern):
            rel = path.relative_to(source)
            if rel.parts and rel.parts[0] == "logs" and path.suffix == ".jsonl":
                continue
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if path.is_file():
                shutil.copy2(path, target)

    scan_root = dest / "_pii_scan"
    scan_root.mkdir(exist_ok=True)
    for path in view.pii_extra_paths:
        rel = path.relative_to(source)
        target = scan_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file():
            shutil.copy2(path, target)

    # Mirror non-jsonl text logs for G1 (shape C app.log style under source)
    for spec in (cfg.get("logs") or {}).get("sources") or []:
        if spec.get("format") != "plain":
            continue
        for path in glob_files(source, spec.get("glob", "")):
            rel = path.relative_to(source)
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)

    view.root = dest
    return dest, view