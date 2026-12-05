from __future__ import annotations


class IntakeError(Exception):
    """ブラウザへ返してよい文言だけを持つエラー。内部の詳細はサーバ側のログにだけ出す。"""

    def __init__(self, code: str, message: str, status: int = 400, detail: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.detail = detail  # サーバ側ログ専用
