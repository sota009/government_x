from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .check import check
from .inject import inject
from .normalize import build_view, materialize


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="gov.adapter", description="Gov pack adapter CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    pin = sub.add_parser("inject", help="Instructions/contracts for a pipeline stage")
    pin.add_argument("--stage", required=True, choices=["plan", "build", "review", "repair"])
    pin.add_argument("--format", choices=["text", "json"], default="text")
    pin.add_argument("--profile", type=Path, help="gov profile YAML")

    pch = sub.add_parser("check", help="Normalize target and run gates")
    pch.add_argument("--target", required=True, type=Path)
    pch.add_argument("--config", type=Path, help="adapter.yaml mapping")
    pch.add_argument("--profile", type=Path, help="gov profile YAML")
    pch.add_argument("--format", choices=["json", "jsonl", "junit", "sarif", "markdown"], default="jsonl")
    pch.add_argument("--events-jsonl", type=Path, help="also append canonical gate_result events")
    pch.add_argument("--webhook", help="POST canonical events to URL")

    pnorm = sub.add_parser("normalize", help="Write canonical view for debugging")
    pnorm.add_argument("--target", required=True, type=Path)
    pnorm.add_argument("--config", type=Path)
    pnorm.add_argument("--out", type=Path, required=True, help="output directory")

    args = parser.parse_args(argv)

    if args.cmd == "inject":
        try:
            payload = inject(args.stage, profile_path=args.profile, fmt=args.format)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        if args.format == "json":
            import json

            print(json.dumps(payload, indent=2))
        else:
            print(payload.get("output") or payload.get("text", ""))
        return 0

    if args.cmd == "normalize":
        try:
            dest, view = materialize(args.target.resolve(), args.out.resolve(), args.config)
        except (FileNotFoundError, ValueError) as e:
            print(str(e), file=sys.stderr)
            return 2
        if view.errors:
            print("; ".join(view.errors), file=sys.stderr)
            return 2
        import json

        meta = args.out / "canonical-view.json"
        meta.write_text(json.dumps(view.to_dict(), indent=2) + "\n", encoding="utf-8")
        print(f"canonical root: {dest}")
        print(f"view: {meta}")
        return 0

    if args.cmd == "check":
        from .events import EventSink

        sink = None
        if args.events_jsonl or args.webhook:
            sink = EventSink(
                stream=None if args.events_jsonl else sys.stdout,
                jsonl_path=args.events_jsonl,
                webhook_url=args.webhook,
            )
        out = check(
            args.target,
            config_path=args.config,
            profile_path=args.profile,
            output_format=args.format,
            sink=sink,
        )
        if out.get("error") and out.get("exit_code") == 2:
            print(out["error"], file=sys.stderr)
        formatted = out.get("formatted", "")
        if formatted:
            print(formatted, end="" if formatted.endswith("\n") else "\n")
        return int(out.get("exit_code", 1))

    return 2