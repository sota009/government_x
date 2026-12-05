"""Command line entry: python3 -m repair <command>."""

import argparse
import json
import os
import sys

from runner.errors import PreconditionError, RunnerError
from runner.generator import ClaudeGenerator, FixtureGenerator

from . import __version__
from .github import RepairGh
from .loop import Config, Repairer, close_after_merge, manual_unlock


def _default_state_dir():
    return os.environ.get("FACTORY_RUNNER_STATE") or os.path.join(
        os.path.expanduser("~"), ".local", "state", "factory-runner"
    )


def _common(p):
    p.add_argument("--repo", required=True, help="owner/name")
    p.add_argument("--pr", required=True, type=int, help="対象の PR 番号（自動選択はしない）")
    p.add_argument("--base", default="main")
    p.add_argument("--remote-url", default="", help="既定は https://github.com/<repo>.git")
    p.add_argument("--state-dir", default=_default_state_dir())
    p.add_argument("--git-name", default="factory-repair")
    p.add_argument("--git-email", default="factory-repair@users.noreply.github.com")
    p.add_argument("--reviewer", action="append", default=[],
                   help="修正要求を信頼するレビュー担当の GitHub ログイン（複数可）。なければ CI の失敗だけを見る")
    p.add_argument("--trust-author", action="append", default=[],
                   help="対象にする PR 作成者（複数可）。既定は gh にログイン中の本人だけ")


def build_parser():
    parser = argparse.ArgumentParser(prog="python3 -m repair", description="factory PR の修復ループ")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="失敗・修正要求を検出し、起票・修復・再検査まで行う")
    _common(run)
    run.add_argument("--yes", action="store_true", help="起票前の確認を省く")
    run.add_argument("--max-attempts", type=int, default=2, help="1 つの修正 Issue で行う修復の上限")
    run.add_argument("--wait-seconds", type=int, default=900, help="1 つの SHA の factory-ci を待つ上限")
    run.add_argument("--poll-seconds", type=int, default=15)
    run.add_argument("--model", default="", help="claude --model に渡す値")
    run.add_argument("--claude-bin", default="claude")
    run.add_argument("--timeout", type=int, default=900)
    run.add_argument("--model-output", default="", help="claude を呼ばず、保存済みの出力 JSON を使う")
    run.add_argument("--result-json", default="", help="結果を JSON で書き出すパス")
    run.add_argument("--keep-workdir", action="store_true")

    st = sub.add_parser("status", help="いまの head SHA の CI・レビュー・修正 Issue を表示する（読み取りのみ）")
    _common(st)

    cl = sub.add_parser("close", help="PR がマージ済みのときだけ、その修正 Issue を閉じる")
    _common(cl)

    un = sub.add_parser("unlock", help="異常終了で残ったロック用ブランチを削除する")
    _common(un)
    un.add_argument("--force-sha", default="", help="他のマシンのロックを、この SHA のときだけ解除")
    return parser


def _config(args):
    if args.repo.count("/") != 1 or any(c in args.repo for c in " \t\\"):
        raise PreconditionError("--repo は owner/name の形で指定してください")
    if args.pr <= 0:
        raise PreconditionError("--pr は正の整数です")
    remote = args.remote_url or f"https://github.com/{args.repo}.git"
    return Config(
        repo=args.repo,
        pr_number=args.pr,
        remote_url=remote,
        state_dir=os.path.abspath(args.state_dir),
        base=args.base,
        git_name=args.git_name,
        git_email=args.git_email,
        use_gh_credentials=remote.startswith("https://github.com/"),
        reviewers=tuple(args.reviewer),
        trusted_authors=tuple(args.trust_author),
        max_attempts=getattr(args, "max_attempts", 2),
        wait_seconds=getattr(args, "wait_seconds", 900),
        poll_seconds=getattr(args, "poll_seconds", 15),
        assume_yes=getattr(args, "yes", False),
        keep_workdir=getattr(args, "keep_workdir", False),
    )


def _emit(result, path=""):
    text = json.dumps(result, ensure_ascii=False, indent=1)
    if path:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text)


def cmd_run(args):
    cfg = _config(args)
    if args.model_output:
        generator = FixtureGenerator(args.model_output)
    else:
        generator = ClaudeGenerator(args.claude_bin, args.model or None, args.timeout)
    repairer = Repairer(cfg, RepairGh(cfg.repo), generator)
    try:
        result = repairer.run()
    except RunnerError as exc:
        _emit({"status": "failed", "repo": cfg.repo, "pr": cfg.pr_number, "error": type(exc).__name__,
               "message": str(exc), "pushed": repairer.pushed}, args.result_json)
        print(f"失敗: {exc}", file=sys.stderr)
        return exc.exit_code
    _emit(result, args.result_json)
    return 0


def cmd_status(args):
    cfg = _config(args)
    _emit(Repairer(cfg, RepairGh(cfg.repo), None).status())
    return 0


def cmd_close(args):
    cfg = _config(args)
    _emit(close_after_merge(cfg, RepairGh(cfg.repo)))
    return 0


def cmd_unlock(args):
    _emit(manual_unlock(_config(args), args.force_sha))
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    handler = {"run": cmd_run, "status": cmd_status, "close": cmd_close, "unlock": cmd_unlock}[args.command]
    try:
        return handler(args)
    except RunnerError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
