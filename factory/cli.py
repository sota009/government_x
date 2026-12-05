"""python3 -m factory {watch|once|status|install|uninstall}

  watch      the standing service: coordinator passes, plus reviewer / resilience / intake as companions
  once       one coordinator pass (add --dry-run to only show what it would do)
  status     read-only: is the service alive, and where does each item stand
  install    register `watch` as a macOS LaunchAgent (starts at login, restarts after a crash)
  uninstall  remove that registration

Exit codes: 0 = ok, 1 = a pass could not read GitHub or an item failed, 2 = cannot run here.
"""

import argparse
import datetime
import json
import os
import shutil
import signal
import sys
import time

from ci import static_check
from intake.formatter import ClaudeFormatter
from intake.issue_form import form_service
from reviewer.cli import DEFAULT_LOGIN, detect_repo
from reviewer.errors import PreconditionError as AccountError
from runner.cli import _default_state_dir as runner_state_dir
from runner.errors import PreconditionError
from runner.generator import ClaudeGenerator

from . import service
from .flow import Coordinator, Settings, State
from .github import FlowGh, use_account

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def log(message):
    print(f"{now()} {message}", flush=True)


def build_parser():
    p = argparse.ArgumentParser(prog="python3 -m factory", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["watch", "once", "status", "install", "uninstall"])
    p.add_argument("--repo", help="owner/name（既定: このクローンの origin）")
    p.add_argument("--login", default=DEFAULT_LOGIN, help=f"使う GitHub アカウント（既定: {DEFAULT_LOGIN}）")
    p.add_argument("--base", default="main")
    p.add_argument("--interval", type=int, default=60, help="巡回の間隔（秒）")
    p.add_argument("--dry-run", action="store_true", help="読んで判断するだけで、GitHub にも git にも書かない")
    p.add_argument("--state-dir", help="既定: ~/.local/state/factory-flow/<owner>__<name>")
    p.add_argument("--runner-state-dir", default=runner_state_dir(), help="runner / repair と共有する状態の場所")
    p.add_argument("--max-runner-attempts", type=int, default=2, help="1 つの Issue 本文に対する実装の試行の上限")
    p.add_argument("--max-repair-attempts", type=int, default=2, help="1 つの修正 Issue で行う修復の上限")
    p.add_argument("--model", default="", help="claude --model に渡す値")
    p.add_argument("--claude-bin", default="claude")
    p.add_argument("--codex-bin", default="codex")
    p.add_argument("--timeout", type=int, default=900, help="claude の 1 回の生成の上限（秒）")
    p.add_argument("--intake-port", type=int, default=8765)
    p.add_argument("--no-intake", action="store_true", help="受付フォームを一緒に起動しない")
    p.add_argument("--no-reviewer", action="store_true", help="Codex のレビュー担当を一緒に起動しない（別に動かす場合）")
    p.add_argument("--no-resilience", action="store_true", help="障害復旧（resilience）を一緒に起動しない")
    return p


def state_dir(args):
    if args.state_dir:
        return args.state_dir
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "factory-flow", args.repo.replace("/", "__"))


def lessons_file(repo):
    """Where resilience/ keeps what it learned; empty while that package is not in this checkout."""
    try:
        from resilience.lessons import default_path
    except ImportError:
        return ""
    return default_path(repo)


def coordinator(args, state, dry_run):
    cfg = Settings(
        repo=args.repo, login=args.login, remote_url=f"https://github.com/{args.repo}.git",
        runner_state_dir=os.path.abspath(args.runner_state_dir), base=args.base, use_gh_credentials=True,
        max_runner_attempts=args.max_runner_attempts, max_repair_attempts=args.max_repair_attempts, dry_run=dry_run,
        lessons_file=lessons_file(args.repo),
    )
    generator = ClaudeGenerator(args.claude_bin, args.model or None, args.timeout)
    # Requests from the issue form are turned into specs by the intake's own checks and formatter (tools off,
    # no GitHub credentials in its environment). Built per issue, on first use: a dry run never gets here.
    formatter = ClaudeFormatter(claude_bin=args.claude_bin, model=args.model)
    return Coordinator(cfg, FlowGh(args.repo, args.login), generator, state, log=log,
                       form_intake=lambda number: form_service(
                           formatter, os.path.join(state.dir, "form-intake"), args.repo, number))


def require_tools(args):
    need = ["git", "gh", args.claude_bin] + ([] if args.no_reviewer else [args.codex_bin])
    missing = [name for name in need if shutil.which(name) is None]
    if missing:  # checked up front: a missing model CLI must not be counted as failed attempts on issues
        raise PreconditionError("見つからないコマンドがあります: " + ", ".join(missing))
    if not getattr(args, "dry_run", False):
        # Nothing is pushed without the full local check (ci.gate), and that needs the pinned tools in this
        # interpreter. Checked up front: otherwise every issue would use up its attempts on the same cause.
        problems = static_check.toolchain_problems()
        if problems:
            raise PreconditionError(
                "この Python にはローカル検査の道具がありません（" + "; ".join(m for _, m in problems) + "）。"
                "準備のあと `.venv/bin/python -m factory ...` で起動してください")


def run_pass(coord, state, interval):
    """One pass; False when it could not be completed. Never raises for a GitHub or item failure."""
    try:
        outcomes = coord.tick()
    except Exception as exc:
        log(f"巡回できませんでした（次の巡回で再試行）: {type(exc).__name__}: {exc}")
        return False
    log(f"巡回完了: 対象 {len(outcomes)} 件")
    if not coord.cfg.dry_run:
        state.heartbeat({"at": now(), "epoch": time.time(), "interval": interval, "pid": os.getpid()})
    return not any(o.status == "error" for o in outcomes)


def cmd_watch(args, once):
    require_tools(args)
    state = State(state_dir(args))
    coord = coordinator(args, state, args.dry_run)
    if once and args.dry_run:
        return 0 if run_pass(coord, state, args.interval) else 1
    with state.lock():
        companions = [] if once else service.sidecars(args, ROOT, log)
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # launchd stops us with SIGTERM: unwind, release claims
        log(f"factory 開始: {args.repo} / {args.login} / 間隔 {args.interval} 秒"
            + (" / 同時に起動: " + ", ".join(c.name for c in companions) if companions else ""))
        try:
            for c in companions:
                c.start()
            while True:
                ok = run_pass(coord, state, args.interval)
                if once:
                    return 0 if ok else 1
                time.sleep(args.interval)
        finally:
            for c in companions:
                c.close()


def cmd_status(args):
    state = State(state_dir(args))
    print(f"サービス: {service.launchd_state(args.repo)}")
    try:
        with open(os.path.join(state.dir, "heartbeat.json"), encoding="utf-8") as fh:
            beat = json.load(fh)
        age = int(time.time() - float(beat.get("epoch", 0)))
        print(f"最後の巡回: {beat.get('at')}（{age} 秒前、間隔 {beat.get('interval')} 秒、pid {beat.get('pid')}）")
    except (OSError, ValueError):
        print("最後の巡回: 記録なし（まだ一度も動いていません）")
    outcomes = coordinator(args, state, dry_run=True).tick()
    print(f"対象: {len(outcomes)} 件（{args.repo}。would-* は次の巡回で行うこと）")
    return 0


def cmd_install(args, argv):
    if sys.platform != "darwin":
        raise PreconditionError("install は macOS（launchd）用です。ほかの OS では `python3 -m factory watch` を"
                                "常駐の仕組み（systemd など）に登録してください")
    require_tools(args)
    watch = [sys.executable, "-m", "factory"] + ["watch" if a == "install" else a for a in argv]
    if not any(a == "--repo" or a.startswith("--repo=") for a in argv):
        watch += ["--repo", args.repo]
    log_path = os.path.join(state_dir(args), "service.log")
    path = service.install(args.repo, watch, ROOT, log_path)
    print(f"登録しました: {path}\nログ: {log_path}\n確認: python3 -m factory status --repo {args.repo}")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    args = build_parser().parse_args(argv)
    try:
        if args.interval < 10:
            raise PreconditionError("--interval は 10 秒以上にしてください")
        args.repo = args.repo or detect_repo()
        if args.command == "uninstall":
            print(f"解除しました: {service.uninstall(args.repo)}")
            return 0
        use_account(args.repo, args.login)
        if args.command == "status":
            return cmd_status(args)
        if args.command == "install":
            return cmd_install(args, argv)
        return cmd_watch(args, once=args.command == "once")
    except (PreconditionError, AccountError) as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        log("factory 停止")
        return 0
