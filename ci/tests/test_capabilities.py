from __future__ import annotations

import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CAP_ROOT = REPO / "gov" / "capabilities"
GATES_ROOT = REPO / "gov" / "gates"


def _load_loader():
    spec = importlib.util.spec_from_file_location(
        "gov_capabilities_loader", CAP_ROOT / "loader.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_contracts():
    spec = importlib.util.spec_from_file_location(
        "capability_contracts", GATES_ROOT / "gate" / "capability_contracts.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_catalog_has_nine_capabilities():
    doc = json.loads((CAP_ROOT / "catalog.json").read_text(encoding="utf-8"))
    ids = [c["id"] for c in doc["capabilities"]]
    assert len(ids) == 9
    assert ids[0] == "identity-link"
    assert ids[-1] == "eligibility-rules"


def test_ward_request_inject_includes_capabilities():
    loader = _load_loader()
    req = REPO / "gov" / "requests" / "ward-office-procedures.md"
    caps = loader.parse_request_capabilities(req)
    assert "identity-link" in caps
    assert "resident-prefill" in caps
    assert "citizen-agent-mcp" in caps
    block = loader.build_capability_inject_block(caps, "spec")
    assert "National ID" in block or "identity-link" in block


def test_manifest_contract_gate_example_manifest():
    contracts = _load_contracts()
    example = json.loads(
        (REPO / "gov" / "contracts" / "examples" / "ward-office-app.gov-manifest.json").read_text()
    )
    findings = contracts.capability_manifest_findings(example, "gov-manifest.json")
    assert findings == []