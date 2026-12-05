"""入力の正規化・識別子・資格情報らしき文字列の検査。"""
from __future__ import annotations

import hashlib
import re
import unicodedata

MAX_REQUEST_CHARS = 4000
MIN_REQUEST_CHARS = 10

# 資格情報らしき文字列。受付は公開可能な開発要求だけを扱うので、見つけたら受け付けない。
_SECRET_PATTERNS = [
    ("GitHubトークン", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("APIキー", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("AWSアクセスキー", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("Slackトークン", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("秘密鍵", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}")),
    (
        "パスワード等の代入",
        re.compile(
            r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)\b\s*[:=]\s*['\"]?[^\s'\"]{8,}"
        ),
    ),
    ("Bearerトークン", re.compile(r"(?i)\bauthorization\s*:\s*(?:bearer|basic|token)\s+\S{8,}")),
]


def normalize_request(text: str) -> str:
    """同じ要求が同じ識別子になるように、表記ゆれだけを吸収する。"""
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t　]+", " ", line).strip() for line in text.split("\n")]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def request_id_for(scope: str, normalized_text: str, capabilities_key: str = "") -> str:
    """作成先と要求本文から決まる識別子。再試行・並行送信の重複防止の鍵。"""
    material = scope + "\n" + normalized_text
    if capabilities_key:
        material += "\ncapabilities:" + capabilities_key
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
    return digest[:24]


def find_secret_kinds(text: str) -> list[str]:
    return [name for name, pattern in _SECRET_PATTERNS if pattern.search(text)]


def redact(text: str, secrets: tuple[str, ...] = ()) -> str:
    """ログ用。既知の秘密値と資格情報らしき文字列を伏せる。"""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    for _name, pattern in _SECRET_PATTERNS:
        text = pattern.sub("***", text)
    return text
