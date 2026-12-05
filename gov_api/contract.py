"""Validation of app/service.json, the declaration that turns the trusted runtime on.

This is the one Python validator for the declaration; other components import it rather than
re-implementing the rules. gov_api/worker.mjs enforces the same rules again on env.SERVICE_CONFIG
(gov_api/tests keeps the two in step, case by case) and gov_api/service.schema.json publishes the
shape. Standard library only.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

CONTRACT_VERSION = 1
PROCEDURE_IDS = ("move-in", "childbirth")
MAX_CONFIG_CHARS = 4096


def contract_errors(doc: Any) -> list[str]:
    """Reasons `doc` (parsed JSON) is not a valid declaration; empty when it is valid."""
    if not isinstance(doc, dict):
        return ["declaration must be a JSON object"]
    errors = []
    extra = sorted(set(doc) - {"version", "procedures"})
    if extra:
        errors.append("unknown keys: " + ", ".join(extra))
    version = doc.get("version")
    if type(version) is not int or version != CONTRACT_VERSION:
        errors.append(f"version must be {CONTRACT_VERSION}")
    procedures = doc.get("procedures")
    if not isinstance(procedures, list) or not procedures:
        errors.append("procedures must be a non-empty array")
    elif any(not isinstance(p, str) or p not in PROCEDURE_IDS for p in procedures):
        errors.append("procedures may only contain: " + ", ".join(PROCEDURE_IDS))
    elif len(set(procedures)) != len(procedures):
        errors.append("procedures must not repeat")
    return errors


class _DuplicateKey(ValueError):
    pass


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise _DuplicateKey("declaration repeats a key")
    return doc


def parse_service_config(text: str) -> dict[str, Any]:
    """Parse and validate declaration text; raises ValueError with every reason.

    Beyond the shape, the text must be the plain spelling of the declaration: apart from JSON
    whitespace it has to equal its own compact serialization. That rules out repeated keys,
    `1.0` or `1e0` for the version and escaped identifiers, so every JSON parser reads the same
    declaration from it.
    """
    if not isinstance(text, str) or not text or len(text) > MAX_CONFIG_CHARS:
        raise ValueError("declaration is empty or too large")
    try:
        doc = json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except _DuplicateKey as exc:
        raise ValueError(str(exc)) from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"declaration is not JSON: {exc.msg}") from exc
    errors = contract_errors(doc)
    if errors:
        raise ValueError("; ".join(errors))
    if re.sub(r"[ \t\n\r]+", "", text) != json.dumps(doc, separators=(",", ":"), ensure_ascii=False):
        raise ValueError("declaration must be written plainly (integer version, no escapes)")
    return {"version": CONTRACT_VERSION, "procedures": list(doc["procedures"])}


def service_config_text(path: Path) -> str:
    """The value for the Worker's SERVICE_CONFIG variable, from a validated app/service.json."""
    doc = parse_service_config(path.read_text(encoding="utf-8"))
    return json.dumps(doc, separators=(",", ":"))
