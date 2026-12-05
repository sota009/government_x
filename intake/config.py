"""サーバ側だけで読む設定。値はブラウザへ返さない。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .formatter import ClaudeFormatter
from .github_client import REPO_RE, DryRunClient, GhCliClient, GitHubApiClient
from .service import IntakeService
from .store import Store

DEFAULT_PORT = 8765
HOST = "127.0.0.1"  # ローカル専用。外部公開はこの受付の対象外なので変更できない。


@dataclass(frozen=True)
class Config:
    repo: str
    token: str
    labels: tuple[str, ...]
    dry_run: bool
    port: int
    state_dir: Path
    claude_bin: str
    claude_model: str
    claude_env_passthrough: tuple[str, ...]

    @property
    def mode(self) -> str:
        if self.dry_run:
            return "dry-run"
        return "api" if self.token else "gh"


def _csv(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


def load_config(environ: Mapping[str, str] = os.environ) -> Config:
    repo = environ.get("INTAKE_GITHUB_REPO", "").strip()
    if repo and not REPO_RE.match(repo):
        raise SystemExit("INTAKE_GITHUB_REPO は owner/name の形で指定してください。")
    dry_run = environ.get("INTAKE_DRY_RUN", "").strip() in ("1", "true", "yes") or not repo
    try:
        port = int(environ.get("INTAKE_PORT", DEFAULT_PORT))
    except ValueError:
        raise SystemExit("INTAKE_PORT は数値で指定してください。")
    default_state = Path(__file__).resolve().parent / ".state"
    return Config(
        repo=repo,
        token=environ.get("INTAKE_GITHUB_TOKEN", "").strip(),
        labels=_csv(environ.get("INTAKE_GITHUB_LABELS", "")),
        dry_run=dry_run,
        port=port,
        state_dir=Path(environ.get("INTAKE_STATE_DIR", "") or default_state),
        claude_bin=environ.get("INTAKE_CLAUDE_BIN", "claude"),
        claude_model=environ.get("INTAKE_CLAUDE_MODEL", "").strip(),
        claude_env_passthrough=_csv(environ.get("INTAKE_CLAUDE_ENV_PASSTHROUGH", "")),
    )


def build_service(config: Config) -> IntakeService:
    store = Store(config.state_dir)
    if config.dry_run:
        client = DryRunClient(config.state_dir / "outbox")
    elif config.token:
        client = GitHubApiClient(config.repo, config.token, config.labels)
    else:
        client = GhCliClient(config.repo, config.labels)
    formatter = ClaudeFormatter(
        claude_bin=config.claude_bin, model=config.claude_model, env_passthrough=config.claude_env_passthrough
    )
    scope = "dry-run" if config.dry_run else f"github:{config.repo.lower()}"
    return IntakeService(formatter, client, store, scope)
