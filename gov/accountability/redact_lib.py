"""Audience-aware redaction for accountability records (stdlib)."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any

SYNTHETIC_NAMES = ["Ada Lovelace", "Grace Hopper", "Alan Turing", "Katherine Johnson"]
CASE_ID_RE = re.compile(r"(?i)\bcase[_-]?id\s*[:#]\s*([a-z0-9_-]{4,})\b")
RAW_CASE_RE = re.compile(r"\b(?:c_[a-z0-9]+|case_[a-z0-9]{4,}|synth_cit_[a-z0-9]+)\b", re.I)
SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
SSN_FRAG_RE = re.compile(r"(?i)\b\d{3}-\d{2}-\d{2}\b")
NAME_RE = re.compile(r"(?i)\b(?:" + "|".join(map(re.escape, SYNTHETIC_NAMES)) + r")\b")
DOB_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
FTI_KEYS = re.compile(r"(?i)(fti|tax_return|irs_|w-2|form_1099)")

DEFAULT_POLICY = {
    "audiences": ["public", "agency", "vendor_internal"],
    "small_count_suppression": {"public_max_exclusive": 11, "public_label": "<11"},
    "hash_case_ids_for_agency": True,
    "salt": "gov-pack-synthetic-accountability",
}

VENDOR_INTERNAL_ONLY_KEYS = {
    "exploit_path",
    "infra_detail",
    "raw_agent_log",
    "prompt_excerpt",
    "security_detail",
}


def load_policy(policy_path: Path | None) -> dict:
    policy = copy.deepcopy(DEFAULT_POLICY)
    if policy_path and policy_path.is_file():
        try:
            import yaml

            loaded = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                policy.update(loaded)
        except ImportError:
            pass
    return policy


def _hash_id(value: str, salt: str) -> str:
    digest = hashlib.sha256(f"{salt}:{value}".encode()).hexdigest()[:12]
    return f"case_hash_{digest}"


def _redact_text(text: str, audience: str, policy: dict) -> str:
    if not isinstance(text, str) or audience == "vendor_internal":
        return text
    out = text
    out = SSN_RE.sub("[REDACTED-SSN]", out)
    out = SSN_FRAG_RE.sub("[REDACTED-SSN-FRAG]", out)
    out = NAME_RE.sub("[REDACTED-NAME]", out)
    if audience == "public":
        out = RAW_CASE_RE.sub("[REDACTED-CASE]", out)
        out = CASE_ID_RE.sub("case_id:[REDACTED-CASE]", out)
    else:
        salt = str(policy.get("salt", DEFAULT_POLICY["salt"]))

        def _hash_match(m):
            return _hash_id(m.group(0), salt)

        out = RAW_CASE_RE.sub(_hash_match, out)

        def _hash_case_label(m):
            return f"case_id:{_hash_id(m.group(1), salt)}"

        out = CASE_ID_RE.sub(_hash_case_label, out)
    return out


def _audience_floor(field_audience: str | None, root_classification: str) -> str:
    order = {"public": 0, "agency": 1, "vendor_internal": 2}
    fa = field_audience or root_classification
    return fa if order.get(fa, 2) >= order.get(root_classification, 0) else root_classification


def _allowed_for(audience: str, min_audience: str) -> bool:
    order = {"public": 0, "agency": 1, "vendor_internal": 2}
    return order.get(audience, 0) >= order.get(min_audience, 0)


def _redact_value(key: str, value: Any, audience: str, policy: dict, root_classification: str, field_audience: str | None):
    min_aud = field_audience or ("vendor_internal" if FTI_KEYS.search(key) else None)
    if min_aud and not _allowed_for(audience, min_aud):
        return None
    if key in VENDOR_INTERNAL_ONLY_KEYS and audience != "vendor_internal":
        return None
    if isinstance(value, dict) and "x-audience" in value and len(value) == 2 and "value" in value:
        wrapped_aud = value.get("x-audience")
        if not _allowed_for(audience, str(wrapped_aud)):
            return None
        return _redact_value(key, value["value"], audience, policy, root_classification, str(wrapped_aud))
    if isinstance(value, dict):
        return redact_object(value, audience, policy, root_classification)
    if isinstance(value, list):
        return [_redact_value(key, item, audience, policy, root_classification, field_audience) for item in value]
    if isinstance(value, str):
        return _redact_text(value, audience, policy)
    if (
        audience == "public"
        and key in ("affected_cases_count", "wrong_decisions_count")
        and isinstance(value, int)
        and 1 <= value < int(policy.get("small_count_suppression", {}).get("public_max_exclusive", 11))
    ):
        return str(policy.get("small_count_suppression", {}).get("public_label", "<11"))
    return value


def redact_object(obj: dict, audience: str, policy: dict, root_classification: str | None = None) -> dict:
    root_classification = root_classification or str(obj.get("classification", "vendor_internal"))
    out: dict = {}
    for key, value in obj.items():
        if key == "x-audience":
            continue
        field_audience = None
        if isinstance(value, dict) and "x-audience" in value:
            field_audience = str(value["x-audience"])
        elif key in ("root_cause", "fix", "improvement") and root_classification == "vendor_internal":
            field_audience = "vendor_internal"
        redacted = _redact_value(key, value, audience, policy, root_classification, field_audience)
        if redacted is not None:
            out[key] = redacted
    return out


def redact_record(record: dict, audience: str, policy: dict | None = None) -> dict:
    policy = policy or DEFAULT_POLICY
    base = redact_object(copy.deepcopy(record), audience, policy)
    return base


def scan_leaks(text: str, audience: str) -> list[str]:
    issues = []
    if SSN_RE.search(text) or SSN_FRAG_RE.search(text):
        issues.append("ssn")
    if NAME_RE.search(text):
        issues.append("name")
    if audience == "public":
        if RAW_CASE_RE.search(text) or CASE_ID_RE.search(text):
            issues.append("case_id")
        if re.search(r'"affected_cases_count"\s*:\s*([1-9]|10)\b', text):
            issues.append("small_count")
    return issues