from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


def get_by_path(obj: Any, dotted: str) -> Any:
    cur = obj
    for part in dotted.split("."):
        if cur is None:
            return None
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def set_by_path(obj: dict, dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    cur: dict = obj
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def apply_value_aliases(value: Any, aliases: dict[str, dict[str, str]]) -> Any:
    if not isinstance(value, str):
        return value
    # aliases keyed by canonical field name are applied at map time per field
    return value


def map_event(raw: dict, field_map: dict[str, str], value_aliases: dict[str, dict[str, str]]) -> dict:
    """Map a core event object to canonical gate event shape."""
    out: dict[str, Any] = {}
    for src_key, val in raw.items():
        if isinstance(val, dict) and not field_map:
            out[src_key] = val
            continue
        canon_key = field_map.get(src_key, src_key)
        if isinstance(canon_key, str) and "." in canon_key:
            set_by_path(out, canon_key, val)
        elif isinstance(canon_key, str):
            aliases = value_aliases.get(canon_key) or value_aliases.get(src_key) or {}
            if isinstance(val, str) and val in aliases:
                val = aliases[val]
            out[canon_key] = val
        else:
            out[src_key] = val

    for canon_field, alias_map in value_aliases.items():
        if canon_field in out and isinstance(out[canon_field], str) and out[canon_field] in alias_map:
            out[canon_field] = alias_map[out[canon_field]]

    # Second pass: explicit field_map for keys not present in raw top-level
    for src, dst in field_map.items():
        if src in raw:
            continue
        v = get_by_path(raw, src)
        if v is not None:
            if isinstance(dst, str) and "." in dst:
                set_by_path(out, dst, v)
            else:
                out[str(dst)] = v
    return out


def load_json_file(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_yaml_file(path: Path) -> Any:
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


def glob_files(root: Path, pattern: str) -> list[Path]:
    if pattern.startswith("/"):
        pattern = pattern.lstrip("/")
    return sorted(root.glob(pattern))


def parse_plain_line(line: str, regex: str) -> dict | None:
    m = re.match(regex, line.strip())
    if not m:
        return None
    return {k: v for k, v in m.groupdict().items() if v is not None}