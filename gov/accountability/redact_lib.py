"""Audience-aware redaction using gov/profile/disclosure_policy.yaml and contract schema."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

GOV_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = GOV_ROOT / "profile" / "disclosure_policy.yaml"
SCHEMA_PATH = GOV_ROOT / "contracts" / "accountability-record.schema.json"

SYNTHETIC_NAMES = ["Ada Lovelace", "Grace Hopper", "Alan Turing", "Katherine Johnson"]
NAME_RE = re.compile(r"(?i)\b(?:" + "|".join(map(re.escape, SYNTHETIC_NAMES)) + r")\b")


def load_policy(policy_path: Optional[Path] = None) -> dict:
    path = policy_path or POLICY_PATH
    if not path.is_file():
        raise FileNotFoundError(f"disclosure policy not found: {path}")
    try:
        import yaml
    except ImportError as e:
        raise RuntimeError("PyYAML required to load disclosure policy") from e
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"invalid policy YAML: {path}")
    return loaded


def load_schema(schema_path: Optional[Path] = None) -> dict:
    path = schema_path or SCHEMA_PATH
    if not path.is_file():
        raise FileNotFoundError(f"accountability schema not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def schema_field_audiences(schema: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, spec in (schema.get("properties") or {}).items():
        if isinstance(spec, dict) and spec.get("x-audience"):
            out[key] = str(spec["x-audience"])
    return out


def _viewer_includes(viewer: str, policy: dict) -> set[str]:
    includes = (policy.get("audience_includes") or {}).get(viewer)
    if includes:
        return set(includes)
    return {viewer}


def _compile_text_patterns(policy: dict) -> list[tuple[re.Pattern, str]]:
    patterns = []
    for entry in (policy.get("free_text_redaction") or {}).get("patterns") or []:
        if not isinstance(entry, dict):
            continue
        patterns.append((re.compile(entry["regex"]), str(entry.get("replacement", "[REDACTED]"))))
    return patterns


def _hash_case(value: str, policy: dict) -> str:
    env_key = ((policy.get("identifier_handling") or {}).get("hash_salt_env")) or ""
    salt = os.environ.get(env_key, "gov-pack-synthetic-accountability")
    digest = hashlib.sha256(f"{salt}:{value}".encode()).hexdigest()[:12]
    return f"case_hash_{digest}"


def _redact_string(text: str, audience: str, policy: dict, patterns: list[tuple[re.Pattern, str]]) -> str:
    if not isinstance(text, str):
        return text
    if audience == "vendor_internal":
        return text
    out = text
    for rx, repl in patterns:
        out = rx.sub(repl, out)
    out = NAME_RE.sub("[REDACTED-NAME]", out)
    case_rule = ((policy.get("identifier_handling") or {}).get("case_id") or {}).get(audience)
    if case_rule == "remove":
        out = re.sub(r"(?i)\bcase[_-]?[a-z0-9]{4,}\b", "[REDACTED-CASE]", out)
    elif case_rule == "salted_hash":

        def _sub(m):
            return _hash_case(m.group(0), policy)

        out = re.sub(r"(?i)\bcase[_-]?[a-z0-9]{4,}\b", _sub, out)
    return out


def _set_by_path(obj: dict, path: str, value: Any) -> None:
    parts = path.split(".")
    cur: Any = obj
    for part in parts[:-1]:
        key = part.replace("[]", "")
        if part.endswith("[]"):
            if not isinstance(cur.get(key), list):
                return
            for item in cur[key]:
                if isinstance(item, dict):
                    _set_by_path(item, ".".join(parts[parts.index(part) + 1 :]), value)
            return
        cur = cur.get(key)
        if not isinstance(cur, dict):
            return
    cur[parts[-1]] = value


def _suppress_small_counts(obj: dict, audience: str, policy: dict) -> None:
    cfg = (policy.get("small_count_suppression") or {}).get(audience) or {}
    min_display = int(cfg.get("min_display", 11 if audience == "public" else 1))
    template = str((policy.get("small_count_suppression") or {}).get("public", {}).get("display_template", "<11"))
    if audience != "public":
        return
    for path in (policy.get("small_count_suppression") or {}).get("applies_to_paths") or []:
        parts = path.split(".")
        if len(parts) != 2:
            continue
        section, field = parts
        parent = obj.get(section)
        if isinstance(parent, dict) and isinstance(parent.get(field), int):
            val = parent[field]
            if 1 <= val < min_display:
                parent[field] = template


def _strip_security(obj: dict, audience: str, policy: dict) -> None:
    if audience == "vendor_internal":
        return
    for path in (policy.get("security_content") or {}).get("vendor_internal_only_paths") or []:
        if path == "root_cause":
            obj.pop("root_cause", None)
        elif path == "timeline[].evidence_ref":
            for item in obj.get("timeline") or []:
                if isinstance(item, dict):
                    item.pop("evidence_ref", None)


def _drop_fti(obj: dict, audience: str, policy: dict) -> None:
    if audience == "vendor_internal":
        return
    for key in (policy.get("fti") or {}).get("fields_containing_fti") or []:
        obj.pop(key, None)


def _filter_schema(record: dict, audience: str, policy: dict, field_aud: dict[str, str]) -> dict:
    if audience == "vendor_internal":
        return copy.deepcopy(record)
    if audience == "public":
        dash = policy.get("public_dashboard") or {}
        out: dict = {}
        for key in dash.get("allowed_top_level_fields") or []:
            if key in record:
                out[key] = copy.deepcopy(record[key])
        for nk, spec in (dash.get("allowed_nested") or {}).items():
            if nk not in record or not isinstance(record[nk], dict):
                continue
            keep = spec.get("fields") or []
            out[nk] = {f: record[nk][f] for f in keep if f in record[nk]}
        return out

    includes = _viewer_includes(audience, policy)
    out = {}
    for key, value in record.items():
        aud = field_aud.get(key, "agency")
        if aud in includes:
            out[key] = copy.deepcopy(value)
    return out


def _walk_redact(node: Any, audience: str, policy: dict, patterns: list[tuple[re.Pattern, str]]) -> Any:
    if isinstance(node, dict):
        return {k: _walk_redact(v, audience, policy, patterns) for k, v in node.items()}
    if isinstance(node, list):
        return [_walk_redact(v, audience, policy, patterns) for v in node]
    if isinstance(node, str):
        return _redact_string(node, audience, policy, patterns)
    return node


def redact_record(
    record: dict,
    audience: str,
    policy: Optional[dict] = None,
    schema: Optional[dict] = None,
) -> dict:
    policy = policy or load_policy()
    schema = schema or load_schema()
    field_aud = schema_field_audiences(schema)
    patterns = _compile_text_patterns(policy)
    base = _filter_schema(record, audience, policy, field_aud)
    base = _walk_redact(base, audience, policy, patterns)
    _strip_security(base, audience, policy)
    _drop_fti(base, audience, policy)
    _suppress_small_counts(base, audience, policy)
    return base


def scan_leaks(text: str, audience: str, policy: Optional[dict] = None) -> list[str]:
    policy = policy or load_policy()
    issues: list[str] = []
    if re.search(r"\b\d{3}-\d{2}-\d{4}\b", text):
        issues.append("ssn")
    if NAME_RE.search(text):
        issues.append("name")
    if audience == "public":
        if re.search(r"(?i)\bcase[_-]?[a-z0-9]{4,}\b", text):
            issues.append("case_id")
        if re.search(r'"(?:affected_cases_count|wrong_decisions_count|cases_to_reprocess)"\s*:\s*([1-9]|10)\b', text):
            issues.append("small_count")
    return issues