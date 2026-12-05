from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .check import check
from .inject import inject
from .normalize import materialize
from .promote import promote_check


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="gov.adapter", description="Gov pack adapter CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    stage_choices = ["spec", "develop", "review", "plan", "build", "repair"]
    pin = sub.add_parser("inject", help="Instructions/contracts for a pipeline stage")
    pin.add_argument("--stage", required=True, choices=stage_choices)
    pin.add_argument("--format", choices=["text", "json"], default="text")
    pin.add_argument("--profile", type=Path, help="gov profile YAML")

    pch = sub.add_parser("check", help="Normalize target or dev URL and run gates")
    tgt = pch.add_mutually_exclusive_group(required=True)
    tgt.add_argument("--target", type=Path, help="local app directory")
    tgt.add_argument("--url", help="deployed dev environment base URL")
    pch.add_argument("--config", type=Path, help="adapter.yaml mapping")
    pch.add_argument("--profile", type=Path, help="gov profile YAML")
    pch.add_argument("--format", choices=["json", "jsonl", "junit", "sarif", "markdown"], default="jsonl")
    pch.add_argument("--events-jsonl", type=Path, help="also append canonical gate_result events")
    pch.add_argument("--webhook", help="POST canonical events to URL")

    pnorm = sub.add_parser("normalize", help="Write canonical view for debugging")
    pnorm.add_argument("--target", required=True, type=Path)
    pnorm.add_argument("--config", type=Path)
    pnorm.add_argument("--out", type=Path, required=True, help="output directory")

    ppro = sub.add_parser("promote-check", help="Dev promotion gate (check + promote|block decision)")
    ppro.add_argument("--url", required=True, help="deployed dev environment base URL")
    ppro.add_argument("--app", required=True, help="application id")
    ppro.add_argument("--version", required=True, help="build version / git sha")
    ppro.add_argument("--config", type=Path, help="adapter.yaml with remote section")
    ppro.add_argument("--profile", type=Path, help="gov profile YAML")
    ppro.add_argument("--draft-out", type=Path, help="accountability draft path on block")
    ppro.add_argument("--events-jsonl", type=Path)
    ppro.add_argument("--webhook")

    args = parser.parse_args(argv)

    if args.cmd == "inject":
        try:
            payload = inject(args.stage, profile_path=args.profile, fmt=args.format)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        if args.format == "json":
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
            target=str(args.target) if args.target else None,
            url=args.url,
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

    if args.cmd == "promote-check":
        from .events import EventSink

        sink = EventSink(
            stream=sys.stdout,
            jsonl_path=args.events_jsonl,
            webhook_url=args.webhook,
        )
        out = promote_check(
            args.url,
            args.app,
            args.version,
            config_path=args.config,
            profile_path=args.profile,
            draft_path=args.draft_out,
            sink=sink,
        )
        print(json.dumps(out["decision"], indent=2))
        return int(out.get("exit_code", 1))

    return 2