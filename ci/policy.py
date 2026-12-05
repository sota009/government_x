"""The team's coding policy, read from ci/policy.json (standard library only).

policy.json is the one source of rule details. From it come:
  - the block in AGENTS.md that interactive agents read (render_block; ci-static fails on drift),
  - the rules handed to the tool-less generation, repair and review models (prompt_rules),
  - which checks a change needs before it is published (scope_of, used by ci.gate).

    python3 -m ci.policy            print the AGENTS.md block
    python3 -m ci.policy --write    rewrite the block in AGENTS.md
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .common import Finding, repo_root

POLICY_FILE = "ci/policy.json"
AGENTS_FILE = "AGENTS.md"
CLAUDE_FILE = "CLAUDE.md"
CLAUDE_IMPORT = "@AGENTS.md"
BEGIN = "<!-- policy:begin (generated from ci/policy.json by `python3 -m ci.policy --write`; do not edit) -->"
END = "<!-- policy:end -->"
AUDIENCES = ("interactive", "generator", "reviewer")

class PolicyError(ValueError):
    """policy.json is missing or not in the expected shape."""


def _need(cond: bool, message: str) -> None:
    if not cond:
        raise PolicyError(message)


def _text(value: Any, what: str) -> str:
    _need(isinstance(value, str) and bool(value.strip()) and "\n" not in value, f"{what} must be one line of text")
    return value


def _prefixes(value: Any, what: str) -> list[str]:
    _need(isinstance(value, list) and all(isinstance(p, str) and p.endswith("/") and not p.startswith("/")
                                          for p in value), f"{what} must be a list of 'dir/' prefixes")
    return list(value)


class Policy:
    def __init__(self, data: Any):
        _need(isinstance(data, dict) and data.get("version") == 1, "policy version must be 1")
        self.scopes: list[dict[str, Any]] = []
        for raw in data.get("scopes") or []:
            _need(isinstance(raw, dict), "each scope must be an object")
            scope = {"id": _text(raw.get("id"), "scope id"), "label": _text(raw.get("label"), "scope label"),
                     "summary": _text(raw.get("summary"), "scope summary"),
                     "inside": _prefixes(raw.get("inside", []), "scope inside"),
                     "outside": _prefixes(raw.get("outside", []), "scope outside")}
            _need(bool(scope["inside"]) != bool(scope["outside"]), "a scope needs exactly one of inside / outside")
            self.scopes.append(scope)
        ids = [s["id"] for s in self.scopes]
        _need(bool(ids) and len(set(ids)) == len(ids), "scope ids must exist and be unique")
        self.rules: list[dict[str, Any]] = []
        for raw in data.get("rules") or []:
            _need(isinstance(raw, dict), "each rule must be an object")
            rule = {"id": _text(raw.get("id"), "rule id"), "text": _text(raw.get("text"), "rule text"),
                    "scopes": raw.get("scopes"), "audiences": raw.get("audiences")}
            _need(isinstance(rule["scopes"], list) and bool(rule["scopes"]) and set(rule["scopes"]) <= set(ids),
                  f"rule {rule['id']}: unknown or missing scopes")
            _need(isinstance(rule["audiences"], list) and bool(rule["audiences"])
                  and set(rule["audiences"]) <= set(AUDIENCES), f"rule {rule['id']}: unknown or missing audiences")
            self.rules.append(rule)
        rule_ids = [r["id"] for r in self.rules]
        _need(bool(rule_ids) and len(set(rule_ids)) == len(rule_ids), "rule ids must exist and be unique")
        tool = data.get("toolchain")
        _need(isinstance(tool, dict), "toolchain is missing")
        python = tool.get("python")
        _need(isinstance(python, list) and len(python) == 2 and all(type(n) is int for n in python),
              "toolchain.python must be [major, minor]")
        self.python: tuple[int, int] = (python[0], python[1])
        self.requirements = _text(tool.get("requirements"), "toolchain.requirements")
        self.venv = _text(tool.get("venv"), "toolchain.venv")
        commands = data.get("commands")
        _need(isinstance(commands, dict), "commands is missing")
        self.setup_command = _text(commands.get("setup"), "commands.setup")
        self.check_command = _text(commands.get("check"), "commands.check")
        self.platforms = _text(data.get("platforms"), "platforms")

    # --- which scope a set of changed paths belongs to -------------------------
    def scope_of(self, paths: list[str]) -> str | None:
        """The one scope every path belongs to, or None (no paths, or a change across scopes)."""
        found = {self._scope_of_path(p) for p in paths}
        return found.pop() if len(found) == 1 else None

    def _scope_of_path(self, path: str) -> str | None:
        for scope in self.scopes:
            if scope["inside"] and path.startswith(tuple(scope["inside"])):
                return scope["id"]
        for scope in self.scopes:
            if scope["outside"] and not path.startswith(tuple(scope["outside"])):
                return scope["id"]
        return None

    def scope(self, scope_id: str) -> dict[str, Any]:
        for scope in self.scopes:
            if scope["id"] == scope_id:
                return scope
        raise PolicyError(f"unknown scope: {scope_id}")

    # --- text for the models ---------------------------------------------------
    def prompt_rules(self, scope_id: str, audience: str) -> str:
        """The checked-in rules that apply to this scope and audience, as prompt lines."""
        self.scope(scope_id)
        _need(audience in AUDIENCES, f"unknown audience: {audience}")
        return "".join(f"- {r['text']}\n" for r in self.rules
                       if scope_id in r["scopes"] and audience in r["audiences"])

    # --- text for AGENTS.md ----------------------------------------------------
    def render_block(self) -> str:
        lines = [BEGIN, "", "## 変更の対象", "", "| Issue のラベル | 対象と、変更してよい場所 |", "|---|---|"]
        lines += [f"| `{s['label']}` | {s['summary']} |" for s in self.scopes]
        lines += ["", "## 規約", ""]
        labels = {s["id"]: s["label"] for s in self.scopes}
        for n, rule in enumerate((r for r in self.rules if "interactive" in r["audiences"]), 1):
            only = "" if len(rule["scopes"]) == len(self.scopes) else \
                "（" + "・".join(f"`{labels[s]}`" for s in rule["scopes"]) + " のみ）"
            lines.append(f"{n}. {rule['text']}{only}")
        version = ".".join(str(n) for n in self.python)
        lines += [
            "", "## push の前に行う検査", "",
            f"対応する環境: {self.platforms}",
            "",
            f"クローンごとに 1 回、リポジトリの直下で準備する（Python {version} 以上。"
            f"`{self.venv}/` に `{self.requirements}` の版を入れる）。",
            "", "```", self.setup_command, "```", "",
            "push の前に毎回、同じ直下で実行し、終了コード 0 を確かめる。GitHub Actions の `factory-ci` と同じ検査で、"
            "道具が入っていない・版が違う場合は失敗する。",
            "", "```", self.check_command, "```", "", END,
        ]
        return "\n".join(lines)


def load(root: Path | None = None) -> Policy:
    """The policy of the checkout this code runs from (trusted), or of `root`."""
    path = (root or repo_root()) / POLICY_FILE
    try:
        return Policy(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        if isinstance(exc, PolicyError):
            raise
        raise PolicyError(f"{POLICY_FILE}: {exc}") from None


def replace_block(text: str, block: str) -> str | None:
    """`text` with the generated block replaced, or None when the markers are not there exactly once."""
    if text.count(BEGIN) != 1 or text.count(END) != 1 or text.index(BEGIN) > text.index(END):
        return None
    return text[:text.index(BEGIN)] + block + text[text.index(END) + len(END):]


def check(root: Path, check_name: str = "ci-static") -> list[Finding]:
    """The entry points every agent reads must exist and agree with policy.json (the minimum rules).

    More specific guidance elsewhere in the repository is allowed; the published app/ is kept free of
    instruction files by ci-site."""
    out: list[Finding] = []
    try:
        policy = load(root)
    except PolicyError as exc:
        return out + [Finding(check_name, "policy-invalid", str(exc), POLICY_FILE)]
    agents = root / AGENTS_FILE
    text = agents.read_text(encoding="utf-8") if agents.is_file() else None
    if text is None:
        out.append(Finding(check_name, "agents-missing", f"{AGENTS_FILE} is required", AGENTS_FILE))
    elif replace_block(text, policy.render_block()) != text:
        out.append(Finding(check_name, "policy-drift",
                           f"the generated block does not match {POLICY_FILE}: run `python3 -m ci.policy --write`",
                           AGENTS_FILE))
    claude = root / CLAUDE_FILE
    if not claude.is_file() or claude.read_text(encoding="utf-8").strip() != CLAUDE_IMPORT:
        out.append(Finding(check_name, "claude-import",
                           f"{CLAUDE_FILE} must contain only `{CLAUDE_IMPORT}` so that every agent reads one text",
                           CLAUDE_FILE))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m ci.policy", description=__doc__)
    parser.add_argument("--write", action="store_true", help=f"rewrite the generated block in {AGENTS_FILE}")
    parser.add_argument("--root", type=Path, default=repo_root())
    args = parser.parse_args(argv)
    try:
        block = load(args.root).render_block()
    except PolicyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not args.write:
        print(block)
        return 0
    path = args.root / AGENTS_FILE
    updated = replace_block(path.read_text(encoding="utf-8"), block) if path.is_file() else None
    if updated is None:
        print(f"error: {AGENTS_FILE} needs the policy:begin / policy:end markers exactly once", file=sys.stderr)
        return 1
    path.write_text(updated, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
