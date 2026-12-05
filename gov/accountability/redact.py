#!/usr/bin/env python3
"""Redact accountability records for public or agency audiences."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from redact_lib import GOV_ROOT, load_policy, redact_record, scan_leaks

DEFAULT_POLICY_PATH = GOV_ROOT / "profile" / "disclosure_policy.yaml"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Redact accountability JSON for an audience.")
    parser.add_argument("--audience", required=True, choices=["public", "agency", "vendor_internal"])
    parser.add_argument("--in", dest="in_path", required=True, help="source record JSON")
    parser.add_argument("--out", dest="out_path", required=True, help="redacted output JSON")
    parser.add_argument(
        "--policy",
        default=str(DEFAULT_POLICY_PATH),
        help="disclosure policy YAML (default gov/profile/disclosure_policy.yaml)",
    )
    args = parser.parse_args(argv)

    policy_path = Path(args.policy)
    policy = load_policy(policy_path if policy_path.is_file() else DEFAULT_POLICY_PATH)

    doc = json.loads(Path(args.in_path).read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        print("input must be a JSON object", file=sys.stderr)
        return 2
    redacted = redact_record(doc, args.audience, policy)
    out = Path(args.out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(redacted, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    leaks = scan_leaks(out.read_text(encoding="utf-8"), args.audience, policy)
    if leaks and args.audience != "vendor_internal":
        print(f"warning: output may still contain {','.join(leaks)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())