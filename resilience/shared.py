"""Shared lessons: the part of the learning that every checkout enforces.

lessons.json is one machine's memory. A lesson that crossed the threshold is
*promoted* into the repository as one small file, through a pull request that
is validated and checked like any other change (promotion.py). After the
merge every clean checkout reads the same files, so the rule is applied on
any workstation and in CI without anybody's local state.

One file per lesson, under resilience/shared-lessons/:

    release-check--<pr>.json   the released behaviour of PR <pr> kept failing
                               the verification on dev. Until now that was only
                               found after the merge, on the deployed site; the
                               shared lesson checks the same texts in app/ before
                               a pull request exists and again in CI.
    ci-site--<rule>.json       a publishability rule kept failing on main. CI
                               (`ci-site`) refuses it on every pull request
                               already; sharing only makes generation hear the
                               rule and stop earlier. It is not a new protection.

    {"evidence": [{"key": "<12 hex>", "run": <id>, "sha": "<40 hex>"}, ...],
     "id": "<lesson id>", "layer": "static:<kind>", "version": 1
     [, "checks": [{"contains": ["<text>"], "path": "/"}]]}      release-check only

Evidence is run references, commits and incident keys. `checks` holds what the
release verified for that pull request: page paths and the short texts the
published page shows, in the bounded form acceptance.clean_checks accepts. No
log line, command, address or name fits in this format, and the bytes are
canonical: one (lesson, evidence, checks) has exactly one file content, so a
pull request can be compared byte for byte with what GitHub's records imply.

`self_test` proves that the layer named in a file really refuses the failure
and accepts a clean tree. A ci-site rule needs a reproducer in PROMOTABLE; a
rule without one stays local and is reported as not shared.
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from .acceptance import clean_checks

VERSION = 1
THRESHOLD = 2  # distinct failed runs one shared lesson is founded on (not a local setting)
CI_SITE, RELEASE_CHECK = "ci-site", "release-check"
REPO_DIR = "resilience/shared-lessons"
DIRECTORY = Path(__file__).resolve().parent / "shared-lessons"
MAX_BYTES = 4000
MAX_FILES = 50  # read at most this many entries of the directory

_NAME = re.compile(r"^(?:ci-site--([a-z][a-z0-9-]{0,39})|release-check--([1-9]\d{0,5}))\.json$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_KEY = re.compile(r"^[0-9a-f]{12}$")
_KEYS = {"evidence", "id", "layer", "version"}
_EVIDENCE_KEYS = {"key", "run", "sha"}


def _page(body, lang=' lang="ja"', title="<title>デモ</title>\n"):
    return (f'<!doctype html>\n<html{lang}>\n<head>\n<meta charset="utf-8">\n{title}</head>\n'
            f"<body>\n{body}\n</body>\n</html>\n")


CLEAN = {"index.html": _page("<p>架空のデモ</p>")}
# rule -> files under app/ that this rule must refuse. Split literals keep these
# examples from looking like real findings to the repository's own hygiene checks.
PROMOTABLE = {
    "broken-link": {"index.html": _page('<a href="missing.html">案内</a>')},
    "pii-email": {"index.html": _page("<p>連絡先: tanaka@city-office" + ".jp</p>")},
    "pii-ssn": {"index.html": _page("<p>番号: 123-45" + "-6789</p>")},
    "local-path": {"index.html": _page("<p>/Users" + "/someone/notes.txt</p>")},
    "localhost-url": {"index.html": _page("<p>確認先: https://local" + "host:8000/</p>")},
    "insecure-url": {"index.html": _page('<a href="http:' + '//example.com/">案内</a>')},
    "html-lang": {"index.html": _page("<p>架空のデモ</p>", lang="")},
    "html-title": {"index.html": _page("<p>架空のデモ</p>", title="")},
    "html-javascript-url": {"index.html": _page('<a href="javascript:void(0)">案内</a>')},
    "link-escapes-site": {"index.html": _page('<a href="../README.md">案内</a>')},
    "external-script-no-sri": {"index.html": _page('<script src="https://example.com/a.js"></script>')},
    "forbidden-file": {**CLEAN, "debug.log": "x\n"},
    "unknown-file-type": {**CLEAN, "data.bin": "x\n"},
}


class SharedError(ValueError):
    """`reason` is a fixed word; nothing from the rejected file is repeated."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def kind_of(lesson):
    """'ci-site' / 'release-check' when this lesson id may be shared, else ''."""
    if not isinstance(lesson, str):
        return ""
    family, _, value = lesson.partition(":")
    if family == "ci-rule" and value.startswith(CI_SITE + "/") and value.split("/", 1)[1] in PROMOTABLE:
        return CI_SITE
    if family == RELEASE_CHECK and re.fullmatch(r"[1-9]\d{0,5}", value):
        return RELEASE_CHECK
    return ""


def slug(lesson):
    """File and branch name part of a lesson that may be shared, else ''."""
    kind = kind_of(lesson)
    return f"{kind}--{re.split('[:/]', lesson)[-1]}" if kind else ""


def lesson_of(name):
    """The lesson id a slug names, else ''."""
    m = _NAME.match(str(name) + ".json")
    if not m:
        return ""
    lesson = f"ci-rule:{CI_SITE}/{m.group(1)}" if m.group(1) else f"{RELEASE_CHECK}:{m.group(2)}"
    return lesson if kind_of(lesson) else ""


def layer(lesson):
    return f"static:{kind_of(lesson)}"


def repo_path(lesson):
    return f"{REPO_DIR}/{slug(lesson)}.json"


def entry(lesson, evidence, checks=None):
    """The one entry for this lesson, evidence ([{"key", "run", "sha"}]) and checks."""
    chosen = sorted(({"key": e["key"], "run": e["run"], "sha": e["sha"]} for e in evidence),
                    key=lambda e: e["run"])
    item = {"evidence": chosen, "id": lesson, "layer": layer(lesson), "version": VERSION}
    if kind_of(lesson) == RELEASE_CHECK:
        item["checks"] = clean_checks(checks)
    return item


def render(item):
    """Canonical bytes of an entry."""
    return json.dumps(item, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def _int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def parse(text, name):
    """The entry in a file of this name, or SharedError. Strict: unknown keys, another
    order or spacing, a rule without a reproducer, repeated runs are all refused."""
    lesson = lesson_of(name[:-5]) if isinstance(name, str) and name.endswith(".json") else ""
    if not lesson:
        raise SharedError("name")
    if not isinstance(text, str) or len(text) > MAX_BYTES:
        raise SharedError("size")
    try:
        data = json.loads(text)
    except ValueError:
        raise SharedError("json") from None
    release = kind_of(lesson) == RELEASE_CHECK
    if not isinstance(data, dict) or set(data) != (_KEYS | {"checks"} if release else _KEYS):
        raise SharedError("fields")
    if not _int(data["version"]) or data["version"] != VERSION or data["layer"] != layer(lesson):
        raise SharedError("version")
    if data["id"] != lesson:
        raise SharedError("id")
    evidence = data["evidence"]
    if not isinstance(evidence, list) or len(evidence) != THRESHOLD:
        raise SharedError("evidence")
    for item in evidence:
        if not isinstance(item, dict) or set(item) != _EVIDENCE_KEYS or not _int(item["run"]) \
                or not 0 < item["run"] < 10 ** 15 or not isinstance(item["sha"], str) \
                or not _SHA.match(item["sha"]) or not isinstance(item["key"], str) or not _KEY.match(item["key"]):
            raise SharedError("evidence")
    runs = [item["run"] for item in evidence]
    if runs != sorted(set(runs)):
        raise SharedError("evidence")  # the same run counts once
    if release and (not data["checks"] or clean_checks(data["checks"]) != data["checks"]):
        raise SharedError("checks")
    if render(data) != text:
        raise SharedError("canonical")
    return data


def load(directory=None):
    """({lesson id: entry}, [problem]) of a checkout. A missing directory is an empty set.
    Consumers use the valid entries; the suite fails on any problem."""
    directory = Path(DIRECTORY if directory is None else directory)
    found, problems = {}, []
    try:
        children = sorted(directory.iterdir(), key=lambda p: p.name)
    except OSError:
        return found, problems
    for child in children[:MAX_FILES]:
        label = child.name.encode("ascii", "replace").decode()[:60]
        if child.is_symlink() or not child.is_file():
            problems.append(f"{label}: not-a-file")
            continue
        try:
            item = parse(child.read_bytes().decode("utf-8"), child.name)
        except SharedError as exc:
            problems.append(f"{label}: {exc.reason}")
            continue
        except (OSError, UnicodeDecodeError):
            problems.append(f"{label}: unreadable")
            continue
        found[item["id"]] = item
    if len(children) > MAX_FILES:
        problems.append("too-many-files")
    return found, problems


def _tree(tmp, files):
    for rel, content in files.items():
        target = Path(tmp) / "app" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return Path(tmp)


def _site_errors(files):
    from ci import site_check  # the factory's own check

    with tempfile.TemporaryDirectory() as tmp:
        return [f.rule for f in site_check.run(_tree(tmp, files))[0] if f.level == "error"]


def _release_problems(checks, present):
    from .lessons import _static_check  # lessons imports this module

    files = {}
    for check in checks:
        rel = check["path"].lstrip("/")
        rel += "index.html" if not rel or rel.endswith("/") else ""
        body = "".join(f"<p>{text}</p>" for text in check["contains"]) if present else "<p>架空のデモ</p>"
        files[rel] = files.get(rel, "") + _page(body)
    with tempfile.TemporaryDirectory() as tmp:
        app = _tree(tmp, files) / "app"
        return [problem for problem in (_static_check(app, check) for check in checks) if problem]


_TESTED: dict = {}


def self_test(lesson, checks=None):
    """{"red", "green"}: the layer of this lesson refuses a tree with the failure and
    accepts a clean one. Both False when nothing in this checkout can prove that."""
    cache = json.dumps([lesson, checks], ensure_ascii=False, sort_keys=True)
    if cache not in _TESTED:
        result = {"red": False, "green": False}
        kind = kind_of(lesson)
        try:
            if kind == CI_SITE:
                rule = lesson.split("/", 1)[1]
                result = {"red": rule in _site_errors(PROMOTABLE[rule]), "green": not _site_errors(CLEAN)}
            elif kind == RELEASE_CHECK and checks and clean_checks(checks) == checks:
                result = {"red": len(_release_problems(checks, False)) == len(checks),
                          "green": not _release_problems(checks, True)}
        except ImportError:
            pass
        _TESTED[cache] = result
    return dict(_TESTED[cache])


def tree_problems(root, directory=None):
    """What the trusted suite and `python3 -m resilience shared` refuse, the same on a
    workstation and in CI: an invalid file, a layer that does not hold, or a checkout whose
    app/ breaks a shared lesson."""
    from .lessons import Lessons

    found, problems = load(directory)
    for lesson, item in sorted(found.items()):
        result = self_test(lesson, item.get("checks"))
        if not (result["red"] and result["green"]):
            problems.append(f"{slug(lesson)}.json: layer-not-enforced")
    return problems + Lessons("", shared=found).verify(root)
