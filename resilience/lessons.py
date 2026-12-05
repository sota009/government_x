"""Lessons: what recurring incidents taught the factory, and how it is applied.

A lesson is a small validated record chosen from a fixed vocabulary. Text
from logs, issues or pages never becomes a lesson: remote evidence can only
*select* an identifier (a `ci-site` rule name, a pull request number), and
that identifier must pass the patterns below. A lesson can only add a
prevention sentence to the generation prompt and one more read-only check
before a pull request is created. It cannot relax a gate, change permissions
or run anything.

Two kinds:

  ci-rule:ci-site/<rule>   a publishability rule that kept failing in CI.
                           Applied by running ci.site_check on the generated
                           tree before the PR exists, reporting only <rule>.
  release-check:<pr>       the released behaviour of PR <pr> kept breaking on
                           dev. Applied by evaluating that PR's checks
                           against app/: the declaration in the tree being
                           built (deploy/release-checks/<pr>.json, read with
                           the release script's own loader) or, when the
                           release derived them from the issue the PR closes,
                           the acceptance texts stored with the lesson
                           (see acceptance.py for what may be stored).

Two sources, read together:

  lessons.json             this machine's observations. Active at `threshold`.
  resilience/shared-lessons/   lessons promoted into the repository (shared.py).
                           Always active, on every checkout, whatever the
                           local file or threshold says.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from pathlib import Path

from . import shared as shared_lessons
from .acceptance import clean_checks

VERSION = 1
THRESHOLD = 2  # occurrences before a lesson is applied
MAX_LESSONS = 20
MAX_EVIDENCE = 10
MAX_TEXT = 80

CI_CHECK = "ci-site"
_RULE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
_EVIDENCE = re.compile(r"^(run|repair):\d{1,15}(:\d{1,3})?$")
_ID = re.compile(rf"^(?:ci-rule:{CI_CHECK}/([a-z][a-z0-9-]{{0,39}})|release-check:([1-9]\d{{0,5}}))$")
_APP_PATH = re.compile(r"^app(/[A-Za-z0-9._-]+)*$")

# Host-written prevention sentences. Unknown rule names get the generic one.
RULE_ADVICE = {
    "broken-link": "ページ内のリンク・画像・スクリプトの参照先は、必ず app/ の中に実在するファイルにする。",
    "pii-email": "メールアドレスは example.com / example.jp / .example / .test のドメインだけを使う。",
    "pii-ssn": "SSN 形式の番号（3桁-2桁-4桁）は書かない。必要なら 000- で始まる明らかに架空の値にする。",
    "local-path": "開発者の端末のパス（/Users/… /home/… C:\\Users\\…）を書かない。",
    "localhost-url": "localhost や 127.0.0.1 の URL を書かない。",
    "insecure-url": "http:// や // で始まる URL を参照しない。",
    "html-lang": "すべての HTML ページの <html> に lang を付ける。",
    "html-title": "すべての HTML ページに <title> を入れる。",
    "html-javascript-url": "javascript: の URL を使わない。",
    "link-escapes-site": "app/ の外を指すリンクを書かない。",
    "external-script-no-sri": "外部のスクリプトを読み込まない。",
    "forbidden-file": "公開できない種類のファイル（.env、鍵、ログ、バックアップなど）を作らない。",
    "unknown-file-type": "既知のテキスト・画像・フォント以外の種類のファイルを作らない。",
}


def default_path(repo, state_dir=None):
    """Where the incident agent persists lessons for one repository."""
    base = state_dir or os.environ.get("FACTORY_RESILIENCE_STATE") or os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state"),
        "factory-resilience",
    )
    return os.path.join(base, repo.replace("/", "__"), "lessons.json")


def lesson_ids(findings=(), prs=()):
    """Lesson identifiers that this evidence may select. Everything else is dropped."""
    out = []
    for f in findings:
        rule, path = str(f.get("rule", "")), str(f.get("path", ""))
        if f.get("check") == CI_CHECK and _RULE.match(rule) and _APP_PATH.match(path):
            out.append(f"ci-rule:{CI_CHECK}/{rule}")
    for pr in prs:
        if isinstance(pr, int) and not isinstance(pr, bool) and 0 < pr < 1_000_000:
            out.append(f"release-check:{pr}")
    return sorted(set(out))


def _valid(entry):
    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not _ID.match(entry["id"]):
        return None
    evidence = entry.get("evidence")
    if not isinstance(evidence, list):
        return None
    evidence = [e for e in evidence if isinstance(e, str) and _EVIDENCE.match(e)][:MAX_EVIDENCE]
    since = entry.get("since")
    clean = {"id": entry["id"], "evidence": evidence,
             "since": since if isinstance(since, str) and re.match(r"^[0-9T:+.Z-]{10,40}$", since) else ""}
    checks = clean_checks(entry.get("checks")) if entry["id"].startswith("release-check:") else []
    if checks:
        clean["checks"] = checks
    return clean


class Lessons:
    """The persisted set. `threshold` occurrences make a lesson active.
    `shared`: {id: entry} of the checkout's shared lessons; read from the tree when None."""

    def __init__(self, path="", threshold=THRESHOLD, shared=None):
        self.path = str(path or "")
        self.threshold = max(1, int(threshold))
        self.entries = {}
        self.changed = False
        self.shared = dict(shared_lessons.load()[0] if shared is None else shared)
        if not self.path:
            return
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return  # missing or damaged: no lessons, never a crash
        if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("lessons"), list):
            return
        for raw in data["lessons"][:MAX_LESSONS]:
            entry = _valid(raw)
            if entry:
                self.entries[entry["id"]] = entry

    def observe(self, lesson_id, evidence, now="", checks=None):
        """Count one more occurrence. Returns True when the lesson just became active.
        `checks`: issue-derived checks of a release-check lesson (kept only if storable)."""
        if not _ID.match(lesson_id) or not _EVIDENCE.match(evidence):
            return False
        entry = self.entries.get(lesson_id)
        if entry is None:
            if len(self.entries) >= MAX_LESSONS:
                return False
            entry = self.entries[lesson_id] = {"id": lesson_id, "evidence": [], "since": ""}
        stored = clean_checks(checks) if lesson_id.startswith("release-check:") else []
        if stored and stored != entry.get("checks"):
            entry["checks"] = stored
            self.changed = True
        if evidence in entry["evidence"] or len(entry["evidence"]) >= MAX_EVIDENCE:
            return False
        entry["evidence"].append(evidence)
        self.changed = True
        if len(entry["evidence"]) == self.threshold:
            entry["since"] = now
            return True
        return False

    def is_local(self, lesson_id):
        """This machine saw it `threshold` times."""
        return len(self.entries.get(lesson_id, {}).get("evidence", ())) >= self.threshold

    def is_active(self, lesson_id):
        return lesson_id in self.shared or self.is_local(lesson_id)

    def active(self):
        return sorted(i for i in {*self.entries, *self.shared} if self.is_active(i))

    def to_dict(self):
        return {"version": VERSION, "threshold": self.threshold,
                "lessons": [dict(self.entries[i], active=self.is_active(i)) for i in sorted(self.entries)]}

    def save(self):
        if not self.path or not self.changed:
            return
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, self.path)
        self.changed = False

    # ------------------------------------------------------------ consumers

    def _split(self):
        rules, prs = [], []
        for lesson_id in self.active():
            kind, _, value = lesson_id.partition(":")
            if kind == "ci-rule":
                rules.append(value.split("/", 1)[1])
            else:
                prs.append(int(value))
        return rules, prs

    def _checks(self, root, pr):
        """A declaration in the tree wins, as in the release; else what the lesson stored."""
        lesson_id = f"release-check:{pr}"
        return (_release_checks(root, pr) or self.entries.get(lesson_id, {}).get("checks")
                or self.shared.get(lesson_id, {}).get("checks") or [])

    def instructions(self, root=None):
        """Trusted prevention rules for the generation prompt ('' when none)."""
        rules, prs = self._split()
        lines = []
        for rule in rules:
            advice = RULE_ADVICE.get(rule, "この検査に通る内容にする。")
            lines.append(f"- 過去に繰り返し失敗した検査 `{CI_CHECK}/{rule}`: {advice}")
        for pr in prs:
            for check in self._checks(root, pr):
                texts = "、".join(f"「{_plain(t)}」" for t in check["contains"][:5])
                lines.append(f"- 公開済みの動作（PR {pr}）を壊さない: ページ `{check['path']}` に {texts} を残す。")
        if not lines:
            return ""
        return "再発防止（過去の障害から工場が学んだ規則。必ず守る）:\n" + "\n".join(lines[:MAX_LESSONS]) + "\n"

    def verify(self, root):
        """Regression findings for the tree at `root` (which contains app/).
        Read-only; returns strings for the runner's failure report."""
        rules, prs = self._split()
        out = []
        if rules:
            for f in _site_findings(Path(root)):
                if f.level == "error" and f.rule in rules:
                    where = f.path + (f":{f.line}" if f.line else "")
                    out.append(f"[lesson ci-rule:{CI_CHECK}/{f.rule}] {where}: {f.message}"[:300])
        for pr in prs:
            for check in self._checks(root, pr):
                problem = _static_check(Path(root) / "app", check)
                if problem:
                    out.append(f"[lesson release-check:{pr}] app{check['path']}: {problem}"[:300])
        return out[:50]


def _plain(text):
    return " ".join(str(text).split()).replace("`", "'")[:MAX_TEXT]


def _site_findings(root):
    try:
        from ci import site_check  # the factory's own check, not anything from the generated tree
    except ImportError:
        return []
    return site_check.run(root)[0]


_RELEASE = []
RELEASE_MODULE = "factory_release"


def release_module():
    """deploy/release.py of the factory's own tree, loaded once.

    It is loaded by its path, not by `import`: deploy/ is a script directory, and a
    name looked up on sys.path could be answered by another file. The module is
    registered in sys.modules before it runs, as the import system does, because
    its dataclasses look their own module up there while the classes are created.
    """
    if not _RELEASE:
        path = Path(__file__).resolve().parent.parent / "deploy" / "release.py"
        module = None
        spec = importlib.util.spec_from_file_location(RELEASE_MODULE, path) if path.is_file() else None
        if spec and spec.loader:
            module = importlib.util.module_from_spec(spec)
            sys.modules[RELEASE_MODULE] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                sys.modules.pop(RELEASE_MODULE, None)
                raise
        _RELEASE.append(module)
    return _RELEASE[0]


def _release_checks(root, pr):
    """Declared checks of one PR with status 200, from the tree being built. [] when unreadable."""
    release = release_module()
    if release is None or root is None:
        return []
    try:
        checks = release.load_checks(Path(root) / release.CHECKS_DIR, int(pr))
    except release.GuardError:
        return []
    return [c for c in checks if c["status"] == 200]


def _static_check(app, check):
    """What the dev site would answer for this check, decided from the files."""
    rel = check["path"].lstrip("/")
    target = app / rel if rel else app
    if target.is_dir():
        target = target / "index.html"
    if target.is_symlink() or not target.is_file():
        return "公開済みのページがありません"
    try:
        text = target.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return "公開済みのページを読めません"
    missing = [t for t in check["contains"] if t not in text]
    return f"公開済みの文言がありません: {_plain(missing[0])}" if missing else ""
