"""python3 -m gov.factory run-ward-e2e [--request PATH] [--out PATH]"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .pipeline import run_ward_pipeline


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m gov.factory", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run-ward-e2e", help="Intake → inject → gates → CI → dashboard JSONL")
    run.add_argument("--request", type=Path, help="gov request markdown (default ward-office)")
    run.add_argument("--out", type=Path, help="output JSONL path under gov/demo/runs/")
    args = parser.parse_args(argv)
    if args.cmd != "run-ward-e2e":
        return 2
    try:
        out = run_ward_pipeline(request_path=args.request, log_path=args.out)
    except Exception as exc:
        print(f"pipeline failed: {exc}", file=sys.stderr)
        return 1
    print(f"ok wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())