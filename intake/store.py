"""受付の状態（整形結果と作成済みIssue）をローカルのファイルに保持する。

要求ごとのロックはファイルロック（flock）なので、同じ要求が同時に来ても、
サーバを再起動しても、サーバを2つ立ててしまっても、処理は1つずつ順に進む。
要求の原文は保存しない（保存するのは整形結果とIssueの番号・URLだけ）。
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import time
from pathlib import Path
from typing import Iterator, Optional

_ID_RE = re.compile(r"^[0-9a-f]{24}$")


def is_request_id(value: object) -> bool:
    return isinstance(value, str) and bool(_ID_RE.match(value))


class Store:
    def __init__(self, state_dir: Path):
        self._dir = Path(state_dir)
        self._records = self._dir / "requests"
        self._locks = self._dir / "locks"
        for path in (self._records, self._locks):
            path.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self._dir, 0o700)

    @property
    def state_dir(self) -> Path:
        return self._dir

    @contextlib.contextmanager
    def lock(self, request_id: str) -> Iterator[None]:
        """同じ要求についての処理を直列にする（スレッド間・プロセス間）。"""
        if not is_request_id(request_id):
            raise ValueError("不正な識別子")
        fd = os.open(self._locks / f"{request_id}.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def get(self, request_id: str) -> Optional[dict]:
        if not is_request_id(request_id):
            return None
        try:
            return json.loads((self._records / f"{request_id}.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return None

    def put(self, request_id: str, record: dict) -> None:
        if not is_request_id(request_id):
            raise ValueError("不正な識別子")
        record = dict(record, updated_at=int(time.time()))
        path = self._records / f"{request_id}.json"
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
