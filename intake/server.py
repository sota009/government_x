"""ローカル専用の受付サーバ（127.0.0.1 のみ）。標準ライブラリだけで動く。"""
from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

from .config import HOST, Config, build_service, load_config
from .errors import IntakeError
from .safety import redact
from .service import IntakeService

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/static/app.css": ("app.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/motion-intake.js": ("motion-intake.js", "text/javascript; charset=utf-8"),
}
MAX_BODY_BYTES = 32 * 1024
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


def make_handler(service: IntakeService, dry_run: bool, log: Callable[[str], None]):
    class Handler(BaseHTTPRequestHandler):
        server_version = "intake"
        sys_version = ""

        def log_message(self, fmt, *args):  # アクセスログは出さない（要求文を残さない）
            pass

        # --- 共通 ----------------------------------------------------------
        def _allowed_hosts(self) -> set[str]:
            port = self.connection.getsockname()[1]  # 受け付けた接続のローカル側＝待ち受けポート
            return {f"127.0.0.1:{port}", f"localhost:{port}"}

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: dict) -> None:
            self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _error(self, status: int, code: str, message: str) -> None:
            self._json(status, {"error": {"code": code, "message": message}})

        def _host_ok(self) -> bool:
            # DNSリバインディング対策: ローカルの名前で呼ばれたときだけ応答する。
            return self.headers.get("Host", "") in self._allowed_hosts()

        # --- GET -----------------------------------------------------------
        def do_GET(self):
            if not self._host_ok():
                return self._error(403, "forbidden", "このサーバはローカル専用です。")
            path = self.path.split("?", 1)[0]
            if path == "/api/status":
                # 作成先のリポジトリ名やトークンは返さない。モードだけ。
                return self._json(200, {"dry_run": dry_run})
            if path == "/api/capabilities":
                try:
                    return self._json(200, service.catalog())
                except IntakeError as exc:
                    return self._error(exc.status, exc.code, exc.message)
            entry = STATIC_FILES.get(path)
            if entry is None:
                return self._error(404, "not_found", "ページが見つかりません。")
            self._send(200, (STATIC_DIR / entry[0]).read_bytes(), entry[1])

        # --- POST ----------------------------------------------------------
        def do_POST(self):
            if not self._host_ok():
                return self._error(403, "forbidden", "このサーバはローカル専用です。")
            # 他サイトからの送信（CSRF）を拒否する。
            origin = self.headers.get("Origin")
            if origin is not None and origin not in {f"http://{h}" for h in self._allowed_hosts()}:
                return self._error(403, "forbidden", "この画面以外からの送信は受け付けません。")
            if self.headers.get("X-Intake-Request") != "1":
                return self._error(403, "forbidden", "この画面以外からの送信は受け付けません。")
            if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
                return self._error(415, "bad_request", "JSON で送信してください。")
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self._error(411, "bad_request", "Content-Length が必要です。")
            if length < 0 or length > MAX_BODY_BYTES:
                return self._error(413, "too_long", "送信内容が大きすぎます。")
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError:
                return self._error(400, "bad_request", "送信内容を読み取れませんでした。")
            path = self.path.split("?", 1)[0]
            try:
                if path == "/api/format":
                    result = service.prepare(data.get("text"), data.get("public_ok"), data.get("capabilities"))
                elif path == "/api/submit":
                    result = service.submit(data.get("text"), data.get("public_ok"), data.get("capabilities"))
                elif path == "/api/issues":
                    result = service.create(data.get("request_id"))
                else:
                    return self._error(404, "not_found", "ページが見つかりません。")
            except IntakeError as exc:
                if exc.detail:
                    log(f"[intake] {exc.code}: {exc.detail}")
                return self._error(exc.status, exc.code, exc.message)
            except Exception as exc:  # 内部の詳細はブラウザへ出さない
                log(f"[intake] internal: {type(exc).__name__}: {exc}")
                return self._error(500, "internal", "サーバ側でエラーが発生しました。")
            self._json(200, result)

    return Handler


def make_server(service: IntakeService, port: int, dry_run: bool, secrets: tuple[str, ...] = (),
                log_stream=None) -> ThreadingHTTPServer:
    def log(message: str) -> None:
        print(redact(message, secrets), file=log_stream or sys.stderr, flush=True)

    server = ThreadingHTTPServer((HOST, port), make_handler(service, dry_run, log))
    server.daemon_threads = True
    return server


def main() -> None:
    config: Config = load_config()
    server = make_server(build_service(config), config.port, config.dry_run, (config.token,))
    port = server.server_address[1]
    mode = {
        "dry-run": f"ドライラン（GitHubへは送らず、{config.state_dir / 'outbox'} に本文を書き出します）",
        "api": "GitHub API（サーバ側の環境変数のトークンを使用）",
        "gh": "gh CLI（サーバ側でログイン済みのアカウントを使用）",
    }[config.mode]
    print(f"受付を開始しました: http://{HOST}:{port}/", file=sys.stderr)
    print(f"作成先のモード: {mode}", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
