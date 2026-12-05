#!/usr/bin/env python3
"""Validate contracts/examples against gov-manifest.schema.json (stdlib + jsonschema)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

PAIRS = [
    ("gov-manifest.schema.json", "examples/once-only-app.gov-manifest.json"),
    ("gov-manifest.schema.json", "examples/ward-office-app.gov-manifest.json"),
    (
        "accountability-record.schema.json",
        "examples/incident-fy2027-limits.json",
    ),
]


def main() -> int:
    try:
        import jsonschema
    except ImportError:
        print("jsonschema required: pip install jsonschema", file=sys.stderr)
        return 2

    results = []
    for schema_name, example_name in PAIRS:
        schema = json.loads((ROOT / schema_name).read_text())
        example_path = ROOT / example_name
        doc = json.loads(example_path.read_text())
        jsonschema.validate(doc, schema)
        results.append({"ok": True, "schema": schema_name, "example": str(example_path)})
    print(json.dumps({"validated": results}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())