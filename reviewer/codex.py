"""Run the real Codex CLI as the reviewer, with nothing to act on.

It gets the prompt on stdin, an empty temporary working directory, a read-only
sandbox, no user config/rules/plugins/MCP, and an environment without GitHub
credentials. The answer must match a JSON schema, and it is discarded if the
event stream shows that the model used any tool at all.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from typing import Any, Mapping

from .errors import ModelError, PreconditionError
from .review import SCHEMA

_ENV_PASS = {"PATH", "HOME", "CODEX_HOME", "USER", "LOGNAME", "SHELL", "LANG", "TMPDIR", "TERM",
             "OPENAI_API_KEY", "OPENAI_BASE_URL", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY",
             "https_proxy", "http_proxy", "no_proxy", "all_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR",
             "NODE_EXTRA_CA_CERTS"}
_ENV_PASS_PREFIXES = ("LC_",)
# Event items that are only the model thinking or answering. Anything else is tool use.
_PASSIVE_ITEMS = {"agent_message", "reasoning"}
# Tools are switched off before the run; check_events() then also discards a run that used one anyway.
_DISABLED_FEATURES = ("shell_tool", "unified_exec", "apps", "plugins", "memories", "hooks", "browser_use",
                      "computer_use")


def scrubbed_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Environment for the model process: no GitHub or other service tokens."""
    environ = os.environ if environ is None else environ
    return {k: v for k, v in environ.items() if k in _ENV_PASS or k.startswith(_ENV_PASS_PREFIXES)}


def check_events(stdout: str) -> None:
    """Refuse the run unless it completed one turn without using any tool."""
    completed = False
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            raise ModelError("codex のイベントを読めません") from None
        if not isinstance(event, dict):
            raise ModelError("codex のイベントを読めません")
        kind = str(event.get("type") or "")
        if kind.startswith("item."):
            item = event.get("item")
            item_type = item.get("type") if isinstance(item, dict) else None
            if item_type not in _PASSIVE_ITEMS:
                raise ModelError(f"モデルがツールを使おうとしたため、この判定は破棄します（{item_type}）")
        elif kind in ("turn.failed", "error"):
            raise ModelError("codex がエラーを返しました: " + json.dumps(event, ensure_ascii=False)[:300])
        elif kind == "turn.completed":
            completed = True
    if not completed:
        raise ModelError("codex の応答が完了しませんでした")


class CodexReviewer:
    def __init__(self, codex_bin: str = "codex", model: str | None = None, timeout: int = 600,
                 environ: Mapping[str, str] | None = None):
        self.codex_bin = codex_bin
        self.model = model
        self.timeout = timeout
        self.environ = environ

    def command(self, workdir: str, schema_path: str, out_path: str) -> list[str]:
        cmd = [self.codex_bin, "exec",
               "--sandbox", "read-only",  # no writes, no network for anything it might try
               "-c", 'approval_policy="never"',
               "-c", 'web_search="disabled"',
               "--skip-git-repo-check", "--ephemeral",
               "--ignore-user-config", "--ignore-rules",  # no MCP servers, profiles or rules from the user
               "--color", "never", "--json",
               "--output-schema", schema_path, "-o", out_path, "-C", workdir]
        for feature in _DISABLED_FEATURES:
            cmd += ["--disable", feature]
        if self.model:
            cmd += ["-m", self.model]
        return cmd + ["-"]  # prompt on stdin

    def version(self) -> str:
        try:
            proc = subprocess.run([self.codex_bin, "--version"], capture_output=True, text=True, timeout=30,
                                  env=scrubbed_env(self.environ))
        except FileNotFoundError:
            raise PreconditionError(f"codex が見つかりません: {self.codex_bin}") from None
        except subprocess.TimeoutExpired:
            raise PreconditionError("codex --version が応答しません") from None
        if proc.returncode != 0 or not proc.stdout.strip():
            raise PreconditionError("codex --version が失敗しました")
        return proc.stdout.strip().splitlines()[0][:60]

    def review(self, prompt: str) -> Any:
        """Returns the parsed JSON answer (still untrusted; validate it)."""
        with tempfile.TemporaryDirectory(prefix="factory-review-") as tmp:
            work = os.path.join(tmp, "empty")
            os.mkdir(work)
            schema_path, out_path = os.path.join(tmp, "schema.json"), os.path.join(tmp, "answer.json")
            with open(schema_path, "w", encoding="utf-8") as fh:
                json.dump(SCHEMA, fh)
            try:
                proc = subprocess.run(self.command(work, schema_path, out_path), input=prompt,
                                      capture_output=True, text=True, timeout=self.timeout, cwd=work,
                                      env=scrubbed_env(self.environ))
            except FileNotFoundError:
                raise PreconditionError(f"codex が見つかりません: {self.codex_bin}") from None
            except subprocess.TimeoutExpired:
                raise ModelError(f"codex が {self.timeout} 秒で終わりませんでした") from None
            if proc.returncode != 0:
                raise ModelError(f"codex が終了コード {proc.returncode} で失敗しました: {proc.stderr.strip()[-300:]}")
            check_events(proc.stdout)
            if os.listdir(work):
                raise ModelError("モデルが作業ディレクトリにファイルを作ったため、この判定は破棄します")
            try:
                with open(out_path, encoding="utf-8") as fh:
                    return json.load(fh)
            except (OSError, ValueError):
                raise ModelError("codex の最終出力を JSON として読めません") from None
