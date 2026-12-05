"""What a generated government app must contain, and whether one candidate does.

A request that selected government capabilities (the ids the intake recorded
in the issue; the caller reads them, this module reads no issue text) is
answered by two things in app/:

  manifest  `app/gov-manifest.json`, valid against the checked-in
            `gov/contracts/gov-manifest.schema.json`, listing exactly the
            selected capabilities, each with its block (the key the catalog
            names, the shape of `gov/capabilities/<id>/manifest-contract.json`).
  screen    `app/index.html`, one screen a resident can operate: it names the
            capabilities and procedures of the manifest in fixed attributes,
            has at least one control and one result region that is empty
            until the control is used.

The manifest, the screen and (when the app declares the shared API)
`app/service.json` must name the same procedures. A manifest or a file that is
a whole copy of one checked in under gov/ is refused: the demonstration's
output is never passed off as a request's. Sharing a name or a procedure with
a sample is not a copy and is allowed.

A request that selected nothing gets no rule and no extra screen, and cannot
switch a capability on. Later requests may keep updating a generated app:
what it already lists stays valid.

Everything here reads files and never runs generated code. The schema, the
catalog and the samples come from this checkout (trusted), never from the
candidate. Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from gov.capabilities.loader import catalog_by_id
from gov_api.contract import PROCEDURE_IDS, parse_service_config

CHECK = "gov-output"
MANIFEST_FILE = "gov-manifest.json"  # below app/
MANIFEST_PATH = "app/" + MANIFEST_FILE
SERVICE_FILE = "service.json"  # below app/; its shape belongs to gov_api/contract.py
SERVICE_PATH = "app/" + SERVICE_FILE
SCREEN_FILE = "index.html"
SCREEN_PATH = "app/" + SCREEN_FILE
API_CAPABILITY = "citizen-agent-mcp"  # the catalog id whose procedures come from app/service.json
MAX_MANIFEST_BYTES = 64_000
MAX_SCREEN_BYTES = 200_000
MAX_SHOWN = 12  # findings of one kind

# The fixed attributes of the screen (invisible to the resident; nothing else is added to the page for them).
ATTR_CAPABILITY = "data-gov-capability"
ATTR_PROCEDURE = "data-gov-procedure"
ATTR_ACTION = "data-gov-action"
ATTR_RESULT = "data-gov-result"

_GOV_ROOT = Path(__file__).resolve().parents[1] / "gov"
_SCHEMA_PATH = _GOV_ROOT / "contracts" / "gov-manifest.schema.json"
_PLACEHOLDER_PREFIX = "example_"  # manifest-contract.json marks "replace me" values this way
_COPY_EXTENSIONS = (".html", ".css", ".js", ".json", ".svg", ".txt")
_MIN_COPY_BYTES = 256
_CONTROL_TAGS = ("button", "input", "select", "textarea")
_INERT_INPUTS = ("hidden", "image", "reset")
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


class OutputContractError(ValueError):
    """The selection, the schema or a file is not in the shape this module can judge."""


def _finding(path: str, message: str) -> str:
    return f"[{CHECK}] {path}: {message}"


# --- trusted inputs from this checkout -----------------------------------------
@lru_cache(maxsize=1)
def manifest_schema() -> dict[str, Any]:
    return json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def capability_block(capability_id: str) -> tuple[str, dict[str, Any]]:
    """(manifest key, example block) of one catalog capability, from its manifest-contract.json."""
    entry = catalog_by_id().get(capability_id)
    if entry is None:
        raise OutputContractError(f"カタログにない capability です: {capability_id[:64]}")
    key = entry.get("manifest_key")
    doc = json.loads((_GOV_ROOT / "capabilities" / capability_id / "manifest-contract.json").read_text(encoding="utf-8"))
    if not isinstance(key, str) or not isinstance(doc, dict) or set(doc) != {key} or not isinstance(doc[key], dict):
        raise OutputContractError(f"capability {capability_id} の manifest-contract.json がカタログの manifest_key と合いません")
    return key, doc[key]


def normalize_selection(selected_ids: Iterable[str]) -> tuple[str, ...]:
    """The selected ids in catalog order. An id the catalog does not have is an error, never dropped."""
    ids = list(selected_ids or ())
    known = catalog_by_id()
    if any(not isinstance(i, str) or i not in known for i in ids) or len(set(ids)) != len(ids):
        raise OutputContractError("選択された capability に、カタログにない ID か重複があります")
    return tuple(i for i in known if i in ids)


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


@lru_cache(maxsize=1)
def placeholders() -> frozenset[str]:
    """Values of the capability contracts that stand for "write your own here"."""
    found = set()
    for capability_id in catalog_by_id():
        found |= {s for s in _strings(capability_block(capability_id)[1]) if s.startswith(_PLACEHOLDER_PREFIX)}
    return frozenset(found)


def _sample_manifests(value: Any, depth: int = 0) -> Iterable[dict[str, Any]]:
    if isinstance(value, dict):
        if isinstance(value.get("app_name"), str) and isinstance(value.get("programs"), list):
            yield value
        elif depth < 4:
            for item in value.values():
                yield from _sample_manifests(item, depth + 1)
    elif isinstance(value, list) and depth < 4:
        for item in value:
            yield from _sample_manifests(item, depth + 1)


def _canonical(doc: Any) -> str:
    return hashlib.sha256(json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


@lru_cache(maxsize=1)
def samples() -> tuple[frozenset[str], frozenset[str]]:
    """(manifest digests, file digests) of what is checked in under gov/: the demonstration's manifests
    (whatever their spelling or file) and its pages. Only a whole copy matches: an app that shares a name or
    a procedure with a sample is not a copy."""
    manifests, files = set(), set()
    for path in sorted(_GOV_ROOT.rglob("*")):
        if not path.is_file() or path.is_symlink() or not path.name.endswith(_COPY_EXTENSIONS):
            continue
        raw = path.read_bytes()
        if len(raw) >= _MIN_COPY_BYTES:
            files.add(hashlib.sha256(raw).hexdigest())
        if path.suffix != ".json":
            continue
        try:
            doc = json.loads(raw.decode("utf-8"))
        except ValueError:
            continue
        manifests |= {_canonical(sample) for sample in _sample_manifests(doc)}
    return frozenset(manifests), frozenset(files)


def _squash(text: str) -> str:
    return " ".join(text.split()).casefold()


# --- the schema, checked with the standard library --------------------------------
_ANNOTATIONS = {"$schema", "$id", "title", "description"}
_KEYWORDS = {"type", "additionalProperties", "required", "properties", "items", "minItems", "minLength", "enum",
             "const", "minimum"}
_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool}


def schema_errors(value: Any, schema: Mapping[str, Any], where: str = "") -> list[str]:
    """Why `value` does not satisfy `schema` ([] = it does).

    Covers the keywords gov-manifest.schema.json uses. A keyword this function does not implement raises
    OutputContractError instead of being skipped, so a schema that grows can never be half-checked."""
    unknown = set(schema) - _ANNOTATIONS - _KEYWORDS
    if unknown:
        raise OutputContractError("スキーマに、この検査が扱えないキーワードがあります: " + ", ".join(sorted(unknown)))
    at = where or "(全体)"
    if "const" in schema and (value != schema["const"] or type(value) is not type(schema["const"])):
        return [f"{at} は {json.dumps(schema['const'], ensure_ascii=False)} でなければなりません"]
    if "enum" in schema and not any(value == item and type(value) is type(item) for item in schema["enum"]):
        return [f"{at} は決められた値のどれかでなければなりません"]
    kind = schema.get("type")
    if kind is not None:
        if kind == "integer":
            ok = type(value) is int
        elif kind in _TYPES:
            ok = isinstance(value, _TYPES[kind])
        else:
            raise OutputContractError(f"スキーマの type を扱えません: {kind}")
        if not ok:
            return [f"{at} の型が違います（{kind}）"]
    errors: list[str] = []
    if isinstance(value, str) and len(value) < schema.get("minLength", 0):
        errors.append(f"{at} が短すぎます")
    if type(value) is int and "minimum" in schema and value < schema["minimum"]:
        errors.append(f"{at} が小さすぎます（{schema['minimum']} 以上）")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{at} の要素が足りません（{schema['minItems']} 個以上）")
        if "items" in schema:
            for index, item in enumerate(value):
                errors += schema_errors(item, schema["items"], f"{where}[{index}]")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for name in schema.get("required", ()):
            if name not in value:
                errors.append(f"{at} に {name} がありません")
        extra = schema.get("additionalProperties", True)
        if extra not in (True, False):
            raise OutputContractError("スキーマの additionalProperties を扱えません")
        for name, item in value.items():
            if name in properties:
                errors += schema_errors(item, properties[name], f"{where}.{name}" if where else name)
            elif extra is False:
                errors.append(f"{at} にスキーマにないキーがあります: {name[:40]}")
    return errors


# --- reading the candidate ----------------------------------------------------------
def _read_regular(path: str, limit: int) -> bytes | None:
    """Bytes of a regular file, None when there is none. Links, special files and oversize are errors."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise OutputContractError("読めません") from None
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise OutputContractError(f"{limit} バイト以下の通常ファイルにしてください")
    try:
        with open(path, "rb") as handle:
            return handle.read(limit + 1)
    except OSError:
        raise OutputContractError("読めません") from None


class _Repeated(ValueError):
    pass


def _no_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise _Repeated()
    return doc


def parse_manifest(raw: bytes) -> dict[str, Any]:
    """The manifest as written, or OutputContractError. Nothing is repaired or defaulted."""
    if len(raw) > MAX_MANIFEST_BYTES:
        raise OutputContractError(f"{MAX_MANIFEST_BYTES} バイト以下にしてください")
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_repeats)
    except _Repeated:
        raise OutputContractError("同じキーが繰り返されています") from None
    except (UnicodeDecodeError, ValueError):
        raise OutputContractError("UTF-8 の JSON として読めません") from None
    if not isinstance(doc, dict):
        raise OutputContractError("JSON オブジェクトではありません")
    return doc


def parse_service(raw: bytes) -> dict[str, Any]:
    """`app/service.json` as gov_api/contract.py accepts it (the one definition of its shape)."""
    try:
        return parse_service_config(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise OutputContractError("gov_api/contract.py の検証を通りません") from None


def listed_capabilities(manifest: Mapping[str, Any]) -> list[str]:
    items = manifest.get("capabilities")
    return [i["id"] for i in items if isinstance(i, dict) and isinstance(i.get("id"), str)] if isinstance(items, list) else []


class _Screen(HTMLParser):
    """What the entry page declares in the fixed attributes, and its text. Nothing is executed."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.capabilities: list[str] = []
        self.procedures: list[str] = []
        self.controls = 0
        self.results: list[dict[str, Any]] = []
        self.scripts = 0
        self.text: list[str] = []
        self._open: list[dict[str, Any]] = []  # result regions not closed yet
        self._skip: str | None = None  # inside <script> / <style>
        self._script: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {name.lower(): (value or "") for name, value in attrs}
        for region in self._open:
            if region["tag"] == tag:
                region["depth"] += 1
        if ATTR_CAPABILITY in a:
            self.capabilities.append(a[ATTR_CAPABILITY])
        if ATTR_PROCEDURE in a:
            self.procedures.append(a[ATTR_PROCEDURE])
        if (ATTR_ACTION in a and tag in _CONTROL_TAGS and "disabled" not in a
                and not (tag == "input" and a.get("type", "").lower() in _INERT_INPUTS)):
            self.controls += 1
        if ATTR_RESULT in a:
            live = a.get("role", "").lower() in ("status", "alert", "log") or a.get("aria-live", "").lower() in ("polite", "assertive")
            region = {"tag": tag, "depth": 1, "live": live or tag == "output", "text": "", "children": 0}
            self.results.append(region)
            if tag not in _VOID_TAGS:
                self._open.append(region)
        else:
            for region in self._open:
                region["children"] += 1
        if tag in ("script", "style"):
            self._skip = tag
            if tag == "script":
                self._script = {"src": bool(a.get("src", "").strip()), "text": ""}

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag == self._skip:
            if self._script is not None and (self._script["src"] or self._script["text"].strip()):
                self.scripts += 1
            self._skip = self._script = None
        for region in list(self._open):
            if region["tag"] == tag:
                region["depth"] -= 1
                if region["depth"] <= 0:
                    self._open.remove(region)

    def handle_data(self, data: str) -> None:
        if self._skip:
            if self._script is not None:
                self._script["text"] += data
            return
        self.text.append(data)
        for region in self._open:
            region["text"] += data


def read_screen(raw: bytes) -> _Screen:
    screen = _Screen()
    try:
        screen.feed(raw.decode("utf-8"))
        screen.close()
    except Exception:  # html.parser is lenient: this is a page that cannot be read at all
        raise OutputContractError("HTML として読めません") from None
    return screen


# --- judging one candidate -----------------------------------------------------------
def _same_set(shown: Sequence[str], wanted: Sequence[str], path: str, attribute: str, what: str) -> list[str]:
    out = []
    missing = [w for w in wanted if w not in shown]
    extra = sorted({s for s in shown if s not in wanted})
    if missing:
        out.append(_finding(path, f"{what}のうち、画面に {attribute} で示されていないものがあります: " + ", ".join(missing[:MAX_SHOWN])))
    if extra:
        out.append(_finding(path, f"{attribute} に、設定ファイル（{MANIFEST_PATH}）にない値があります: "
                            + ", ".join(e[:40] or "（空）" for e in extra[:MAX_SHOWN])))
    return out


def _screen_findings(app_dir: str, manifest: Mapping[str, Any], capabilities: Sequence[str],
                     service: Mapping[str, Any] | None) -> list[str]:
    try:
        raw = _read_regular(os.path.join(app_dir, SCREEN_FILE), MAX_SCREEN_BYTES)
        if raw is None:
            return [_finding(SCREEN_PATH, "画面がありません。選択された機能を操作できる 1 画面が必要です")]
        screen = read_screen(raw)
    except OutputContractError as error:
        return [_finding(SCREEN_PATH, str(error))]
    programs = [p for p in manifest.get("programs", []) if isinstance(p, str)]
    out = _same_set(screen.capabilities, capabilities, SCREEN_PATH, ATTR_CAPABILITY, "選択された機能")
    out += _same_set(screen.procedures, programs, SCREEN_PATH, ATTR_PROCEDURE, "手続き（programs）")
    if not screen.controls:
        out.append(_finding(SCREEN_PATH, f"住民が操作できる要素がありません。{ATTR_ACTION} を付けた、無効化されていない "
                            "button / input / select / textarea が 1 つ以上必要です"))
    if not screen.scripts:
        out.append(_finding(SCREEN_PATH, "スクリプトがないため、操作しても結果が変わりません"))
    if not screen.results:
        out.append(_finding(SCREEN_PATH, f"操作の結果を表示する要素（{ATTR_RESULT}）がありません"))
    for region in screen.results:
        if not region["live"]:
            out.append(_finding(SCREEN_PATH, f'{ATTR_RESULT} の要素には role="status" か aria-live が必要です'))
        if region["text"].strip() or region["children"]:
            out.append(_finding(SCREEN_PATH, f"{ATTR_RESULT} の要素は、操作の前は空でなければなりません"
                                "（結果は住民の操作から表示する。あらかじめ書いた結果は認めません）"))
    page = _squash(" ".join(screen.text))
    name = manifest.get("app_name")
    if isinstance(name, str) and name.strip() and _squash(name) not in page:
        out.append(_finding(SCREEN_PATH, f"設定ファイルの app_name が画面の文言（title を含む）にありません: {name[:60]}"))
    for procedure, workflow in ((service or {}).get("workflows") or {}).items():
        if _squash(workflow["title"]) not in page:
            out.append(_finding(SCREEN_PATH, f"{SERVICE_PATH} の手続き {procedure} の題名が画面にありません: {workflow['title']}"))
    return out


def _copy_findings(app_dir: str) -> list[str]:
    digests = samples()[1]
    out = []
    for dirpath, dirnames, filenames in os.walk(app_dir, followlinks=False):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            if not name.endswith(_COPY_EXTENSIONS) or os.path.islink(full) or not os.path.isfile(full):
                continue
            if _MIN_COPY_BYTES <= os.path.getsize(full) <= MAX_SCREEN_BYTES:
                with open(full, "rb") as handle:
                    if hashlib.sha256(handle.read()).hexdigest() in digests:
                        rel = "app/" + os.path.relpath(full, app_dir).replace(os.sep, "/")
                        out.append(_finding(rel, "gov/ にチェックイン済みの見本と同じ内容です。見本を結果として流用できません"))
    return out[:MAX_SHOWN]


def _manifest_findings(app_dir: str, manifest: dict[str, Any]) -> list[str]:
    """The manifest against the schema, the catalog, the samples and the app's own declaration."""
    try:
        broken = schema_errors(manifest, manifest_schema())
    except OutputContractError as error:
        return [_finding(MANIFEST_PATH, str(error))]
    if broken:  # the cross-checks below assume the shape
        return [_finding(MANIFEST_PATH, "スキーマ（gov/contracts/gov-manifest.schema.json）に合いません: " + reason)
                for reason in broken[:MAX_SHOWN]]
    out = []
    capabilities, programs = listed_capabilities(manifest), manifest["programs"]
    if len(set(capabilities)) != len(capabilities):
        out.append(_finding(MANIFEST_PATH, "capabilities に同じ ID が複数あります"))
    if len(set(programs)) != len(programs):
        out.append(_finding(MANIFEST_PATH, "programs に同じ手続きが複数あります"))
    for capability_id in catalog_by_id():
        key = capability_block(capability_id)[0]
        if capability_id in capabilities and key not in manifest:
            out.append(_finding(MANIFEST_PATH, f"capability {capability_id} の設定 {key} がありません"))
        if capability_id not in capabilities and key in manifest:
            out.append(_finding(MANIFEST_PATH, f"{key} は capability {capability_id} の設定です。capabilities にない機能の設定は書けません"))
    copied = sorted({s for s in _strings(manifest) if s in placeholders()})
    if copied:
        out.append(_finding(MANIFEST_PATH, "見本の仮の値がそのまま残っています: " + ", ".join(copied[:MAX_SHOWN])))
    if _canonical(manifest) in samples()[0]:
        out.append(_finding(MANIFEST_PATH, "gov/ にチェックイン済みの見本の設定と同じ内容です。見本を結果として流用できません"))
    if API_CAPABILITY not in capabilities and manifest["agent_interface"]["tools"]:
        out.append(_finding(MANIFEST_PATH, f"agent_interface.tools は、capability {API_CAPABILITY} がないときは空の配列にします"))
    service = None
    try:
        raw = _read_regular(os.path.join(app_dir, SERVICE_FILE), MAX_MANIFEST_BYTES)
        service = parse_service(raw) if raw is not None else None
    except OutputContractError as error:
        out.append(_finding(SERVICE_PATH, f"{error}。手続きを照合できません"))
    if service is not None:
        if API_CAPABILITY not in capabilities:
            out.append(_finding(MANIFEST_PATH, f"{SERVICE_PATH} がありますが、capabilities に {API_CAPABILITY} がありません"))
        if programs != service["procedures"]:
            out.append(_finding(MANIFEST_PATH, f"programs が {SERVICE_PATH} の procedures（{', '.join(service['procedures'])}）と"
                                "一致しません（同じ ID を同じ順で書く）"))
    if capabilities:  # a manifest without capabilities asks nothing of the screen
        out += _screen_findings(app_dir, manifest, capabilities, service)
        out += _copy_findings(app_dir)
    return out


def _load_manifest(app_dir: str) -> tuple[dict[str, Any] | None, list[str]]:
    try:
        raw = _read_regular(os.path.join(app_dir, MANIFEST_FILE), MAX_MANIFEST_BYTES)
        return (parse_manifest(raw) if raw is not None else None), []
    except OutputContractError as error:
        return None, [_finding(MANIFEST_PATH, str(error))]


def tree_findings(app_dir: str | os.PathLike[str]) -> list[str]:
    """What is wrong with the government output of an app directory, judged without any issue ([] = nothing).

    Usable at any commit: an app without `gov-manifest.json` has nothing to judge and returns []."""
    app = os.fspath(app_dir)
    manifest, problems = _load_manifest(app)
    return problems if manifest is None else _manifest_findings(app, manifest)


UNKNOWN = object()  # the manifest of the base commit was not looked up


def findings(app_dir: str | os.PathLike[str], selected_ids: Iterable[str], procedures: Sequence[str] | None = None,
             base_manifest: Any = UNKNOWN) -> list[str]:
    """What is wrong with one generated change for a request that selected `selected_ids` ([] = nothing).

    `procedures`: the procedure ids the request names for the API, when the issue carries them (the app must
    offer exactly those). `base_manifest`: the bytes of `app/gov-manifest.json` at the commit the change
    starts from, None when that commit has none, UNKNOWN when the caller did not look.

    Every selected capability must be listed. A capability that is listed without being selected must
    already have been listed at the base: an update keeps what the app has, and no change switches a
    capability on that its request did not select. With the base UNKNOWN that second half cannot be judged
    and is left out (it is not counted as checked). A request without a selection on an app without a
    manifest has nothing to satisfy."""
    app = os.fspath(app_dir)
    try:
        selected = normalize_selection(selected_ids)
    except OutputContractError as error:
        return [_finding(MANIFEST_PATH, str(error))]
    manifest, problems = _load_manifest(app)
    if problems:
        return problems
    if manifest is None:
        if not selected:
            return []
        return [_finding(MANIFEST_PATH, "この Issue は行政機能（" + ", ".join(selected) + "）を選択していますが、"
                         "設定ファイルがありません")]
    out = []
    listed = listed_capabilities(manifest)
    missing = [i for i in selected if i not in listed]
    if missing:
        out.append(_finding(MANIFEST_PATH, "Issue が選択した機能が capabilities にありません: " + ", ".join(missing)))
    if base_manifest is not UNKNOWN:
        kept: list[str] = []
        if base_manifest is not None:
            try:
                kept = listed_capabilities(parse_manifest(bytes(base_manifest)))
            except OutputContractError:
                kept = []  # an unreadable base vouches for nothing
        added = sorted({i for i in listed if i not in selected and i not in kept})
        if added:
            out.append(_finding(MANIFEST_PATH, "Issue が選択していない機能を capabilities に足しています: "
                                + ", ".join(i[:64] for i in added[:MAX_SHOWN])))
    programs = manifest.get("programs")
    if selected and procedures and (not isinstance(programs, list) or sorted(map(str, programs)) != sorted(procedures)):
        out.append(_finding(MANIFEST_PATH, "programs が Issue の求める手続き（" + ", ".join(procedures) + "）と一致しません"))
    return out + _manifest_findings(app, manifest)


# --- trusted text for the model (fixed text, catalog ids and checked-in JSON only) -----------
def contract_schema(selected: Sequence[str]) -> dict[str, Any]:
    """The checked-in schema without the blocks of capabilities this request did not select (kept short
    for the prompt; the check itself always uses the whole schema)."""
    schema = json.loads(json.dumps(manifest_schema()))
    keep = {capability_block(i)[0] for i in selected}
    drop = {capability_block(i)[0] for i in catalog_by_id()} - keep
    schema["properties"] = {k: v for k, v in schema["properties"].items() if k not in drop}
    for name in _ANNOTATIONS:
        schema.pop(name, None)
    return schema


def rules(selected_ids: Iterable[str], procedures: Sequence[str] | None = None) -> str:
    """The rule block for the build and repair prompts of one request; "" when nothing was selected.

    Built from fixed sentences, catalog ids and checked-in JSON. No issue text goes in: the request's own
    words reach the model as data (`issue.title`, `issue.goal`), and this text tells it what to derive."""
    selected = normalize_selection(selected_ids)
    if not selected:
        return ""
    blocks = {capability_block(i)[0]: capability_block(i)[1] for i in selected}
    names = "、".join(f"`{i}`" for i in selected)
    lines = [
        f"この Issue は行政機能を選択しています: {names}。app/ は次の 2 つを持つ（新しく作るか、`current_app_files` にあれば"
        "この Issue に合わせて更新する。別の名前のファイルでは代用できない）。",
        f"1. 設定ファイル `{MANIFEST_PATH}`: 下のスキーマに合う JSON。スキーマにないキーは、入れ子の中も含めて書かない。",
        "   - `app_name` は、この Issue（`issue.title` と `issue.goal`）が求めるアプリの名前。`programs` は、この Issue が扱う手続きの ID。"
        "この Issue に書かれていない名前や手続きを作らない。",
        f"   - `capabilities` には、選択された ID を 1 回ずつ書く: {json.dumps([{'id': i} for i in selected], ensure_ascii=False)}。"
        f"`current_app_files` の `{MANIFEST_PATH}` がすでに持つ ID は残してよい。それ以外の ID は足さない。",
        "   - 選択された機能ごとに、下の「機能ごとの設定」のキーを同じ形で書く。選択されていない機能の設定は書かない。"
        f"`{_PLACEHOLDER_PREFIX}` で始まる値は仮の値なので、この Issue の手続きに置き換える。",
        "   - `data_fields` と `consents` には、この画面が実際に扱う項目だけを書く（扱わなければ空の配列）。"
        + ("" if API_CAPABILITY in selected else "`agent_interface.tools` は空の配列にする。"),
        f"2. 画面 `{SCREEN_PATH}`: 住民が 1 回操作して結果を確かめられる 1 画面。画面を増やさない。",
        f"   - 選択された機能ごとに、その機能を表す要素へ `{ATTR_CAPABILITY}=\"<ID>\"` を付ける。"
        f"`programs` の手続きごとに、その手続きを表す要素へ `{ATTR_PROCEDURE}=\"<programs の値>\"` を付ける。設定ファイルにない値は付けない。",
        f"   - 操作する要素（button など）に `{ATTR_ACTION}` を、結果を表示する要素に `{ATTR_RESULT}` と `role=\"status\"` を付ける。"
        "結果の要素は HTML では空にし、住民の操作のあとにスクリプトで表示する。",
        "   - 結果は、住民が選んだ・入力した内容から、この画面の中で求めたものだけにする。受付番号、申請や提出の完了、審査の結果、"
        "通知の送信など、この画面が実際に行っていない処理を行ったことにしない（画面にも、app/ のほかのファイルにも書かない）。",
        "   - `app_name` を画面の文言（title か見出し）に含める。画面の手続き名・機能と設定ファイルの内容を一致させる。",
        "   - 画面から API を呼ばない。住民の資格情報・トークンを画面や設定に書かない。実在のデータを集めない。",
    ]
    if API_CAPABILITY in selected:
        lines.append(
            f"3. `{API_CAPABILITY}` の手続きの出所は `{SERVICE_PATH}`（行政手続き API の宣言。使える ID は "
            + " / ".join(f'"{p}"' for p in PROCEDURE_IDS) + f"）。`{SERVICE_PATH}` を書くとき、`programs` には"
            "その `procedures` と同じ ID を同じ順で書き、宣言に題名（workflows の title）があればその題名を画面に表示する。")
    if procedures:
        lines.append("   - この Issue が求める手続きは " + "、".join(f'"{p}"' for p in procedures)
                     + " です。`programs` にはちょうどこの ID を書く（増やさない・減らさない）。")
    lines += [
        "スキーマ（gov/contracts/gov-manifest.schema.json から、選択された機能の分）:",
        json.dumps(contract_schema(selected), ensure_ascii=False, separators=(",", ":")),
        "機能ごとの設定（形の見本。gov/capabilities/<ID>/manifest-contract.json）:",
        json.dumps(blocks, ensure_ascii=False, separators=(",", ":")),
    ]
    return "\n".join(lines) + "\n"


# --- where the shown values come from (for the dashboard, #63) ----------------------------------
def _digest(raw: bytes | None) -> str | None:
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


def provenance(selected_ids: Iterable[str] | None, files: Mapping[str, bytes | None]) -> dict[str, Any]:
    """What one commit's app/ files say, next to what the issue selected, each with its source.

    `files`: the bytes of `app/gov-manifest.json`, `app/service.json` and `app/index.html` at the exact commit
    (None or absent = the file does not exist there). `selected_ids`: the ids of the issue's marker, or None
    when the issue could not be read. A file that is missing or does not parse is reported as such with
    null values: nothing is filled in from a sample or a default."""
    out: dict[str, Any] = {"selected": {"source": "issue: intake-capabilities-v1", "status": "unknown", "capabilities": None}}
    if selected_ids is not None:
        try:
            out["selected"].update(status="ok", capabilities=list(normalize_selection(selected_ids)))
        except OutputContractError:
            out["selected"]["status"] = "invalid"
    entry: dict[str, Any] = {"source": MANIFEST_PATH, "sha256": _digest(files.get(MANIFEST_PATH)), "status": "missing",
             "app_name": None, "programs": None, "capabilities": None, "settings": None}
    raw = files.get(MANIFEST_PATH)
    if raw is not None:
        try:
            manifest = parse_manifest(raw)
            ok = not schema_errors(manifest, manifest_schema())
        except OutputContractError:
            manifest, ok = None, False
        entry["status"] = "ok" if ok else "invalid"
        if ok and manifest is not None:
            listed = listed_capabilities(manifest)
            keys = {capability_block(i)[0]: i for i in catalog_by_id()}
            entry.update(app_name=manifest["app_name"], programs=list(manifest["programs"]), capabilities=listed,
                         settings={k: manifest[k] for k in keys if k in manifest})
    out["manifest"] = entry
    service: dict[str, Any] = {"source": SERVICE_PATH, "sha256": _digest(files.get(SERVICE_PATH)), "status": "missing",
               "version": None, "procedures": None, "titles": None}
    raw = files.get(SERVICE_PATH)
    if raw is not None:
        try:
            doc = parse_service(raw)
            service.update(status="ok", version=doc["version"], procedures=list(doc["procedures"]),
                           titles={p: w["title"] for p, w in (doc.get("workflows") or {}).items()} or None)
        except OutputContractError:
            service["status"] = "invalid"
    out["service"] = service
    screen: dict[str, Any] = {"source": SCREEN_PATH, "sha256": _digest(files.get(SCREEN_PATH)), "status": "missing",
              "capabilities": None, "procedures": None, "controls": None}
    raw = files.get(SCREEN_PATH)
    if raw is not None:
        try:
            page = read_screen(raw)
            screen.update(status="ok", capabilities=sorted(set(page.capabilities)),
                          procedures=sorted(set(page.procedures)), controls=page.controls)
        except OutputContractError:
            screen["status"] = "invalid"
    out["screen"] = screen
    selected, listed = out["selected"]["capabilities"], entry["capabilities"]
    out["matches_selection"] = None if selected is None or listed is None else set(selected) == set(listed)
    return out
