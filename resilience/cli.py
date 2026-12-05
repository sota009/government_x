"""python3 -m resilience {once|watch|status} --repo owner/name
python3 -m resilience shared

once    one cycle: observe, classify, retry or request a repair, learn. Repeatable.
watch   the same cycle every --interval seconds.
status  print the last recorded status (reads local files only).
shared  check this checkout against the lessons shared in the repository
        (resilience/shared-lessons). Reads local files only; the same check
        runs in the unit suite, so a workstation and CI decide alike.

Exit codes: 0 = ok, 1 = part of the cycle failed (run it again) / `shared` found a problem,
2 = cannot run here (wrong account, gh missing, already running).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from runner.errors import PreconditionError
from runner.github import GitHubError

from . import health, shared
from .agent import Agent, Policy, State
from .github import ResilienceGh
from .lessons import THRESHOLD, Lessons, default_path


def build_parser():
    parser = argparse.ArgumentParser(prog="python3 -m resilience", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["once", "watch", "status", "shared"])
    parser.add_argument("--repo", default="", help="owner/name（shared 以外では必須）")
    parser.add_argument("--login", default="", help="この GitHub アカウントのときだけ動く")
    parser.add_argument("--base", default="main")
    parser.add_argument("--interval", type=int, default=60, help="watch の間隔（秒）")
    parser.add_argument("--state-dir", default="", help="既定は ~/.local/state/factory-resilience/<repo>")
    parser.add_argument("--max-retries", type=int, default=Policy.max_retries, help="一時的な失敗の再実行回数")
    parser.add_argument("--threshold", type=int, default=THRESHOLD, help="再発防止を有効にする発生回数")
    parser.add_argument("--probe-health", action="store_true",
                        help="配備先が Access で保護されているかを 1 回ずつ確認する（配備用の変数が環境にあるときだけ）")
    parser.add_argument("--no-promote", action="store_true",
                        help="再発防止を共有する PR の作成・検証・マージをしない（学習と適用は続ける）")
    parser.add_argument("--dry-run", action="store_true", help="GitHub にもローカルにも書かない")
    parser.add_argument("--gh-bin", default="gh")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "shared":
        root = Path(__file__).resolve().parent.parent
        problems = shared.tree_problems(root)
        print(json.dumps({"shared": sorted(shared.load()[0]), "problems": problems}, ensure_ascii=False))
        return 1 if problems else 0
    try:
        if args.repo.count("/") != 1 or any(c in args.repo for c in " \t\\"):
            raise PreconditionError("--repo は owner/name の形で指定してください")
        if args.interval < 10:
            raise PreconditionError("--interval は 10 秒以上にしてください")
        lessons_path = default_path(args.repo)
        if args.state_dir:
            lessons_path = os.path.join(os.path.abspath(args.state_dir), "lessons.json")
        directory = os.path.dirname(lessons_path)
        if args.command == "status":
            with open(os.path.join(directory, "status.json"), encoding="utf-8") as fh:
                print(fh.read().strip())
            return 0
        gh = ResilienceGh(args.repo, args.gh_bin)
        if args.login and gh.viewer_login() != args.login:
            raise PreconditionError(f"GitHub のアカウントが {args.login} ではありません")
        state = State(directory)
        agent = Agent(
            gh, state, Lessons(lessons_path, args.threshold),
            Policy(base=args.base, max_retries=args.max_retries, promote=not args.no_promote),
            dry_run=args.dry_run,
            health=(lambda: health.probe(os.environ)) if args.probe_health else None,
        )
        with state.lock():
            while True:
                failed = False
                try:
                    status = agent.cycle()
                    failed = bool(status["errors"])
                    print(json.dumps(status, ensure_ascii=False), flush=True)
                except GitHubError as exc:
                    failed = True
                    print(f"GitHub を読めませんでした（次の巡回で再試行）: {exc}", file=sys.stderr, flush=True)
                if args.command == "once":
                    return 1 if failed else 0
                time.sleep(args.interval)
    except PreconditionError as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0
