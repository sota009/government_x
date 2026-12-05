"""Validation of app/service.json, the declaration that turns the trusted runtime on.

This is the one Python validator for the declaration; other components import it rather than
re-implementing the rules. gov_api/worker.mjs enforces the same rules again on env.SERVICE_CONFIG
(gov_api/tests keeps the two in step, case by case) and gov_api/service.schema.json (version 1) and gov_api/docs/service.v2.schema.json publish the
shape. Standard library only.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, TypeGuard

CONTRACT_VERSION = 1  # procedures only; each runs its whole reviewed envelope
WORKFLOW_CONTRACT_VERSION = 2  # adds one declared workflow per procedure
CONTRACT_VERSIONS = (CONTRACT_VERSION, WORKFLOW_CONTRACT_VERSION)
PROCEDURE_IDS = ("move-in", "childbirth")
MAX_CONFIG_CHARS = 4096

# The envelope a version 2 workflow works within, per procedure (the same data as PROCEDURES and
# SCOPES in worker.mjs): the scopes of the resident record it may reuse, and the derived fields an
# accepted submission may store, each with the scope it belongs to.
MANDATORY_SCOPE = "identity"
WORKFLOW_LIMITS: dict[str, dict[str, Any]] = {
    "move-in": {
        "reuse": ("identity", "address", "contact"),
        "persist": {"current_address": "address", "address_since": "address"},
    },
    "childbirth": {
        "reuse": ("identity", "address", "household", "contact"),
        "persist": {"household_members": "household"},
    },
}
WORKFLOW_KEYS = ("title", "reuse", "persist")
MAX_TITLE_CHARS = 40
# A short plain name: ASCII letters, kana, kanji, single spaces, hyphens and parentheses. No
# digits, dots, slashes, colons or @, so a title cannot carry a URL, a token, a date or a number.
TITLE_PATTERN = "^[A-Za-z\u3005\u3041-\u3096\u30a1-\u30fa\u30fb\u30fc\u4e00-\u9fff\uff08\uff09() -]{1,40}$"
_TITLE = re.compile(TITLE_PATTERN[1:-1])


def _distinct_from(value: Any, allowed: Iterable[str]) -> TypeGuard[list[str]]:
    """`value` is a list of distinct strings, each one of `allowed`."""
    choices = set(allowed)
    return (isinstance(value, list) and all(isinstance(v, str) and v in choices for v in value)
            and len(set(value)) == len(value))


def workflow_errors(procedure: str, workflow: Any) -> list[str]:
    """Reasons `workflow` is not a valid version 2 workflow for `procedure`; empty when valid."""
    limits = WORKFLOW_LIMITS[procedure]
    where = f"workflows.{procedure}"
    if not isinstance(workflow, dict):
        return [f"{where} must be an object with: " + ", ".join(WORKFLOW_KEYS)]
    errors = []
    if set(workflow) != set(WORKFLOW_KEYS):
        errors.append(f"{where} must have exactly: " + ", ".join(WORKFLOW_KEYS))
    title = workflow.get("title")
    if (not isinstance(title, str) or not _TITLE.fullmatch(title) or title != title.strip(" ") or "  " in title):
        errors.append(f"{where}.title must be 1-{MAX_TITLE_CHARS} letters (ASCII, kana, kanji) with single spaces, "
                      "hyphens or parentheses only: no digits, URLs or other symbols")
    declared_reuse = workflow.get("reuse")
    reuse: list[str] | None = None
    if _distinct_from(declared_reuse, limits["reuse"]) and MANDATORY_SCOPE in declared_reuse:
        reuse = declared_reuse
    else:
        errors.append(f"{where}.reuse must be distinct scopes from [{', '.join(limits['reuse'])}] "
                      f"and include {MANDATORY_SCOPE}")
    persist = workflow.get("persist")
    if not _distinct_from(persist, limits["persist"]):
        errors.append(f"{where}.persist must be distinct fields from [{', '.join(limits['persist'])}] (may be empty)")
    elif reuse is not None:
        for field in persist:
            if limits["persist"][field] not in reuse:
                errors.append(f"{where}.persist: {field} needs scope {limits['persist'][field]} in reuse")
    return errors


def contract_errors(doc: Any) -> list[str]:
    """Reasons `doc` (parsed JSON) is not a valid declaration; empty when it is valid."""
    if not isinstance(doc, dict):
        return ["declaration must be a JSON object"]
    errors = []
    workflows = "workflows" in doc  # only version 2 has them, and version 2 always does
    extra = sorted(set(doc) - {"version", "procedures", "workflows"})
    if extra:
        errors.append("unknown keys: " + ", ".join(extra))
    version = doc.get("version")
    wanted = WORKFLOW_CONTRACT_VERSION if workflows else CONTRACT_VERSION
    if type(version) is not int or version != wanted:
        if type(version) is int and version == WORKFLOW_CONTRACT_VERSION:
            errors.append(f"version {WORKFLOW_CONTRACT_VERSION} needs workflows")
        else:
            errors.append(f"version must be {wanted}" + (" when workflows are declared" if workflows else ""))
    procedures = doc.get("procedures")
    offered: list[str] | None = None  # the declared procedures, once they are known to be valid
    if not isinstance(procedures, list) or not procedures:
        errors.append("procedures must be a non-empty array")
    elif any(not isinstance(p, str) or p not in PROCEDURE_IDS for p in procedures):
        errors.append("procedures may only contain: " + ", ".join(PROCEDURE_IDS))
    elif len(set(procedures)) != len(procedures):
        errors.append("procedures must not repeat")
    else:
        offered = procedures
    if workflows:
        declared = doc["workflows"]
        if not isinstance(declared, dict):
            errors.append("workflows must be an object with one entry per procedure")
        elif offered is not None:
            if set(declared) != set(offered):
                errors.append("workflows must have exactly one entry per declared procedure: " + ", ".join(offered))
            for procedure in offered:
                if procedure in declared:
                    errors.extend(workflow_errors(procedure, declared[procedure]))
    return errors


def _normalized(doc: dict[str, Any]) -> dict[str, Any]:
    """A valid declaration in canonical key and list order (the order worker.mjs applies)."""
    out: dict[str, Any] = {"version": doc["version"], "procedures": list(doc["procedures"])}
    if "workflows" in doc:
        out["workflows"] = {}
        for procedure in doc["procedures"]:
            workflow, limits = doc["workflows"][procedure], WORKFLOW_LIMITS[procedure]
            out["workflows"][procedure] = {
                "title": workflow["title"],
                "reuse": [s for s in limits["reuse"] if s in workflow["reuse"]],
                "persist": [f for f in limits["persist"] if f in workflow["persist"]],
            }
    return out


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
    `1.0` or `1e0` for the version and escaped characters, so every JSON parser reads the same
    declaration from it. Titles are written as they are (UTF-8), never as \\u escapes.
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
    plain = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).replace(" ", "")
    if re.sub(r"[ \t\n\r]+", "", text) != plain:
        raise ValueError("declaration must be written plainly (integer version, no escapes)")
    return _normalized(doc)


def service_config_text(path: Path) -> str:
    """The value for the Worker's SERVICE_CONFIG variable, from a validated app/service.json.

    Compact JSON in canonical order. A version 2 title is kept as UTF-8 text (not \\u escapes):
    the Worker refuses an escaped spelling, so pass this string on unchanged.
    """
    doc = parse_service_config(path.read_text(encoding="utf-8"))
    return json.dumps(doc, separators=(",", ":"), ensure_ascii=False)
