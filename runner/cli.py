"""Command line entry: python3 -m runner <command>."""

import argparse
import json
import os
import sys

from . import __version__
from .checks import run_fixed_checks
from .errors import PreconditionError, RunnerError
from .generator import ClaudeGenerator, FixtureGenerator
from .github import GhClient, OfflineGitHub, offline_issue
from .issue_spec import parse_issue_body
from .pipeline import Config, Runner, load_state, manual_release
from .gitops import Git


def _default_state_dir():
    return os.environ.get("FACTORY_RUNNER_STATE") or os.path.join(
        os.path.expanduser("~"), ".local", "state", "factory-runner"
    )


def _common(p):
    p.add_argument("--repo", required=True, help="owner/name")
    p.add_argument("--issue", required=True, type=int, help="着手する Issue 番号（自動選択はしない）")
    p.add_argument("--base", default="main")
    p.add_argument("--remote-url", default="", help="既定は https://github.com/<repo>.git")
    p.add_argument("--state-dir", default=_default_state_dir())
    p.add_argument("--git-name", default="factory-runner")
    p.add_argument("--git-email", default="factory-runner@users.noreply.github.com")
    p.add_argument("--offline", action="store_true", help="GitHub に接続しない（実演・検証用）")
    p.add_argument("--issue-file", default="", help="--offline のときの Issue 本文（Markdown）")


def build_parser():
    parser = argparse.ArgumentParser(prog="python3 -m runner", description="Issue -> PR runner")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Issue を claim し、生成・検査して PR を作る")
    _common(run)
    run.add_argument("--yes", action="store_true", help="担当表示のあとの確認を省く")
    run.add_argument("--require-label", default="", help="このラベルがある Issue だけ着手する")
    run.add_argument("--model", default="", help="claude --model に渡す値")
    run.add_argument("--claude-bin", default="claude")
    run.add_argument("--timeout", type=int, default=900)
    run.add_argument("--model-output", default="", help="claude を呼ばず、保存済みの出力 JSON を使う")
    run.add_argument("--extra-instructions", default="", help="運用者が用意した追加規則のファイル")
    run.add_argument("--lessons", default="auto",
                     help="障害から学んだ再発防止のファイル。既定は resilience の保存先、none で無効")
    run.add_argument("--result-json", default="", help="結果を JSON で書き出すパス")
    run.add_argument("--keep-workdir", action="store_true")

    rel = sub.add_parser("release", help="残った claim を解除する")
    _common(rel)
    rel.add_argument("--force-sha", default="", help="他の runner の claim を、この SHA のときだけ解除")

    st = sub.add_parser("status", help="Issue の担当と claim の状態を表示する（読み取りのみ）")
    _common(st)

    chk = sub.add_parser("check", help="app/ にローカル固定テストをかける（読み取りのみ）")
    chk.add_argument("--app", default="app")
    chk.add_argument("--json", action="store_true")

    par = sub.add_parser("parse-issue", help="Issue 本文ファイルを解析して表示する")
    par.add_argument("file")
    return parser


def _config(args):
    if args.repo.count("/") != 1 or any(c in args.repo for c in " \t\\"):
        raise PreconditionError("--repo は owner/name の形で指定してください")
    if args.issue <= 0:
        raise PreconditionError("--issue は正の整数です")
    remote = args.remote_url or f"https://github.com/{args.repo}.git"
    if args.offline and not args.remote_url:
        raise PreconditionError("--offline では --remote-url（ローカルのリポジトリ）が必要です")
    extra = ""
    if getattr(args, "extra_instructions", ""):
        with open(args.extra_instructions, encoding="utf-8") as fh:
            extra = fh.read()
    lessons = getattr(args, "lessons", "none")
    if lessons == "auto" and not args.offline:
        try:
            from resilience.lessons import default_path
            lessons = default_path(args.repo)
        except ImportError:
            lessons = "none"
    return Config(
        lessons_file="" if lessons in ("none", "auto") else lessons,
        repo=args.repo,
        issue_number=args.issue,
        remote_url=remote,
        state_dir=os.path.abspath(args.state_dir),
        base=args.base,
        git_name=args.git_name,
        git_email=args.git_email,
        use_gh_credentials=remote.startswith("https://github.com/") and not args.offline,
        assume_yes=getattr(args, "yes", False),
        require_label=getattr(args, "require_label", ""),
        extra_instructions=extra,
        keep_workdir=getattr(args, "keep_workdir", False),
    )


def _github(args, need_issue=True):
    if not args.offline:
        return GhClient(args.repo)
    if args.issue_file:
        issue = offline_issue(args.issue, args.issue_file)
    elif need_issue:
        raise PreconditionError("--offline では --issue-file が必要です")
    else:
        issue = {"number": args.issue, "title": "", "body": "", "state": "OPEN",
                 "assignees": [], "labels": [], "url": f"offline://issues/{args.issue}"}
    return OfflineGitHub(issue)


def _emit(result, path=""):
    text = json.dumps(result, ensure_ascii=False, indent=1)
    if path:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text)


def cmd_run(args):
    cfg = _config(args)
    gh = _github(args)
    if args.model_output:
        generator = FixtureGenerator(args.model_output)
    else:
        generator = ClaudeGenerator(args.claude_bin, args.model or None, args.timeout)
    runner = Runner(cfg, gh, generator)
    try:
        result = runner.run()
    except RunnerError as exc:
        failure = {
            "status": "failed", "repo": cfg.repo, "issue": cfg.issue_number,
            "branch": cfg.branch, "error": type(exc).__name__, "message": str(exc),
            "phase": getattr(exc, "phase", None), "findings": getattr(exc, "findings", []),
            "run_id": runner.state.get("run_id"), "state_phase": runner.state.get("phase"),
        }
        _emit(failure, args.result_json)
        print(f"失敗: {exc}", file=sys.stderr)
        for finding in failure["findings"][:20]:
            print(f"  - {finding}", file=sys.stderr)
        return exc.exit_code
    if args.offline:
        pr = gh.prs.get(cfg.branch)
        if pr:
            result["offline_pr"] = {"title": pr["title"], "base": pr["base"], "body": pr["body"]}
        result["offline_comments"] = gh.comments
    _emit(result, args.result_json)
    return 0


def cmd_release(args):
    cfg = _config(args)
    _emit(manual_release(cfg, _github(args, need_issue=False), args.force_sha))
    return 0


def cmd_status(args):
    cfg = _config(args)
    gh = _github(args, need_issue=False)
    issue = gh.get_issue(cfg.issue_number)
    state = load_state(cfg)
    remote = Git(os.getcwd(), cfg.remote_url, cfg.git_name, cfg.git_email, cfg.use_gh_credentials).ls_remote(cfg.branch)
    if remote is None:
        holder = "未着手"
    elif remote in (state.get("claim_sha"), state.get("work_sha")):
        holder = "このマシンの runner"
    else:
        holder = "別の runner"
    _emit({
        "issue": issue["number"], "state": issue["state"], "assignees": issue["assignees"],
        "labels": issue["labels"], "url": issue["url"], "branch": cfg.branch,
        "branch_sha": remote, "claim": holder, "local_phase": state.get("phase"),
        "pr": gh.find_pr(cfg.branch),
    })
    return 0


def cmd_check(args):
    findings, ran = run_fixed_checks(args.app)
    if args.json:
        _emit({"status": "fail" if findings else "pass", "checks_run": ran,
               "findings": [f.to_dict() for f in findings]})
    else:
        for f in findings:
            print(str(f))
        print(f"{'FAIL' if findings else 'PASS'}: {len(ran)} checks, {len(findings)} findings")
    return 1 if findings else 0


def cmd_parse(args):
    with open(args.file, encoding="utf-8") as fh:
        _emit(parse_issue_body(fh.read()).to_dict())
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    handler = {
        "run": cmd_run, "release": cmd_release, "status": cmd_status,
        "check": cmd_check, "parse-issue": cmd_parse,
    }[args.command]
    try:
        return handler(args)
    except RunnerError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
