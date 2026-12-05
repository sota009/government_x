"""python3 -m reviewer {once|watch|status}

Exit codes: 0 = ok, 1 = at least one pull request could not be reviewed,
2 = cannot run here (wrong GitHub account, gh or codex missing, already running).
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .codex import CodexReviewer
from .errors import GitHubError, PreconditionError
from .github import GhClient
from .loop import Reviewer, State
from .review import existing_verdict

DEFAULT_LOGIN = "o-shina"
_REMOTE = re.compile(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$")


def detect_repo() -> str:
    try:
        url = subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True, text=True,
                             timeout=15).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        url = ""
    m = _REMOTE.search(url)
    if not m:
        raise PreconditionError("リポジトリを特定できません。クローンの中で実行するか --repo owner/name を指定してください")
    return m.group(1)


def state_dir(repo: str, override: str | None) -> Path:
    if override:
        return Path(override)
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return Path(base) / "factory-reviewer" / repo.replace("/", "__")


def now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def log(message: str) -> None:
    print(f"{now()} {message}", flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m reviewer", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["once", "watch", "status"])
    parser.add_argument("--repo", help="owner/name（既定: このクローンの origin）")
    parser.add_argument("--login", default=DEFAULT_LOGIN, help=f"使う GitHub アカウント（既定: {DEFAULT_LOGIN}）")
    parser.add_argument("--base", default="main")
    parser.add_argument("--interval", type=int, default=30, help="watch の間隔（秒）")
    parser.add_argument("--dry-run", action="store_true", help="Codex には判定させるが、GitHub には書かない")
    parser.add_argument("--reset", action="store_true", help="失敗の記録を消して、諦めた PR も再試行する")
    parser.add_argument("--state-dir")
    parser.add_argument("--model", help="codex に渡すモデル名（既定: codex の既定）")
    parser.add_argument("--codex-bin", default="codex")
    parser.add_argument("--gh-bin", default="gh")
    return parser


def status(gh: GhClient, reviewer: Reviewer, state: State) -> int:
    try:
        beat = json.loads((state.dir / "heartbeat.json").read_text(encoding="utf-8"))
        age = int(time.time() - float(beat.get("epoch", 0)))
        print(f"最後の巡回: {beat.get('at')}（{age} 秒前、間隔 {beat.get('interval')} 秒、pid {beat.get('pid')}）")
    except (OSError, ValueError):
        print("最後の巡回: 記録なし（まだ一度も動いていません）")
    targets = reviewer.targets()
    print(f"対象の PR: {len(targets)} 件（{gh.repo}、{reviewer.base} 向け、factory/issue-N、open、非 draft）")
    for pr in targets:
        number, sha = int(pr["number"]), pr["head"]["sha"]
        done = existing_verdict(gh.comments(number), gh.login, sha)
        local = state.data.get(str(number)) or {}
        if done:
            text = f"判定済み {done['verdict']} {done['url']}"
        elif local.get("sha") == sha and local.get("gave_up"):
            text = f"諦めた（{local.get('reason')}）"
        elif local.get("sha") == sha and local.get("attempts"):
            text = f"再試行待ち（{local.get('attempts')} 回失敗: {local.get('reason')}）"
        else:
            text = "未判定"
        print(f"  PR #{number} {sha[:9]} {text}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.interval < 5:
            raise PreconditionError("--interval は 5 秒以上にしてください")
        repo = args.repo or detect_repo()
        gh = GhClient(repo, args.login, args.gh_bin)
        gh.authenticate()
        model = CodexReviewer(args.codex_bin, args.model)
        state = State(state_dir(repo, args.state_dir))
        reviewer = Reviewer(gh, model, state, args.base, args.dry_run, log=log)
        if args.command == "status":
            return status(gh, reviewer, state)
        if shutil.which(args.codex_bin) is None:
            raise PreconditionError(f"codex が見つかりません: {args.codex_bin}")
        with state.lock():
            if args.reset:
                state.data.clear()
                state.save()
            log(f"reviewer 開始: {repo} / {args.login} / {model.version()}"
                + (" / dry-run（GitHub には書きません）" if args.dry_run else ""))
            while True:
                failed = False
                try:
                    outcomes = reviewer.cycle()
                    failed = any(o.status in ("retry", "gave-up") for o in outcomes)
                    log(f"巡回完了: 対象 {len(outcomes)} 件")
                except GitHubError as exc:
                    failed = True
                    log(f"GitHub から一覧を取得できませんでした（次の巡回で再試行）: {exc}")
                state.heartbeat({"at": now(), "epoch": time.time(), "interval": args.interval, "pid": os.getpid()})
                if args.command == "once":
                    return 1 if failed else 0
                time.sleep(args.interval)
    except PreconditionError as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 2
    except GitHubError as exc:
        print(f"GitHub の呼び出しに失敗しました: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        log("reviewer 停止")
        return 0


if __name__ == "__main__":
    sys.exit(main())
