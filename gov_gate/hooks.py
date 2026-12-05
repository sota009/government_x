"""The calls the runner, the repair loop, the reviewer and the intake make into gov_gate, one line each.

Each returns "nothing to add" for an issue that selected no capability, and fails in the caller's
own terms (never with missing rules or an unchecked candidate) when the pack cannot be used.
"""
from __future__ import annotations

import os
from typing import Any

from runner.errors import IssueFormatError, PreconditionError

from . import pack, prompts
from .check import APP_DIR, candidate_findings
from .selection import SelectionError, not_verifiable, profile, selected_ids


def route(issue_body: object) -> tuple[str, ...]:
    """Capability ids the spec issue selected. A selection that cannot be read, or that no check of this
    factory can verify, is refused before anything is claimed or generated."""
    try:
        ids = selected_ids(issue_body)
    except SelectionError as exc:
        raise IssueFormatError(str(exc)) from None
    refused = not_verifiable(ids)
    if refused:
        raise IssueFormatError("この行政機能は現在のファクトリーでは検査できません。" + " / ".join(refused))
    return ids


def _procedures(api: Any) -> Any:
    return getattr(api, "procedures", None) or None


def stage_rules(stage: str, ids: tuple[str, ...], api: Any = None) -> str:
    """Trusted prompt text of the pack for `stage`; "" when nothing is selected."""
    try:
        return prompts.rules(stage, ids, _procedures(api))
    except pack.PackUnavailable as exc:
        raise PreconditionError(str(exc)) from None


def base_manifest(root: str) -> bytes | None:
    """app/gov-manifest.json as the change found it (read before the model's files are written)."""
    try:
        with open(os.path.join(root, APP_DIR, profile()["manifest"]), "rb") as fh:
            return fh.read()
    except OSError:
        return None


def findings(root: str, ids: tuple[str, ...], api: Any = None, **output_args: Any) -> list[str]:
    """ci-gov's findings for a candidate tree whose issue selected `ids` (before the push)."""
    return candidate_findings(root, ids, _procedures(api), **output_args)


def review_rules(issue_body: object) -> str:
    """For the reviewer's prompt. A selection or a pack that cannot be read never turns into an approval."""
    try:
        return prompts.rules("review", selected_ids(issue_body))
    except (SelectionError, pack.PackUnavailable) as exc:
        return f"\n行政機能の規則を読み込めませんでした（{exc}）。この差分は approved にしない。\n"


def spec_rules(ids: Any) -> str:
    """For the intake's formatter, when the request selected capabilities."""
    return prompts.rules("spec", tuple(ids))
