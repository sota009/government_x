"""A real SQLite file behind the D1 calls worker.mjs makes, for local runs and tests.

    python3 gov_api/local/d1_sqlite.py migrate DB_FILE MIGRATIONS_DIR
    python3 gov_api/local/d1_sqlite.py serve DB_FILE      # used by serve.mjs over stdin/stdout

`serve` reads one JSON request per line and answers with one JSON line:
    {"id": 1, "statements": [{"sql": "...", "params": [...]}], "batch": false}
A batch runs in one transaction and is rolled back as a whole on error, like D1's batch().
Standard library only. Not part of the deployed Worker.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any


def connect(db_file: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_file, timeout=30, isolation_level=None)
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def split_statements(script: str) -> list[str]:
    statements, current = [], ""
    for line in script.splitlines(keepends=True):
        current += line
        if sqlite3.complete_statement(current):
            if current.strip():
                statements.append(current.strip())
            current = ""
    if current.strip() and not all(ln.strip().startswith("--") or not ln.strip() for ln in current.splitlines()):
        raise ValueError("migration ends with an incomplete statement")
    return statements


def migrate(db_file: str, migrations_dir: str) -> list[str]:
    """Apply not-yet-applied *.sql files in name order, tracked in d1_migrations (as wrangler does)."""
    conn = connect(db_file)
    applied_now = []
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS d1_migrations ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, "
            "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL)"
        )
        done = {row[0] for row in conn.execute("SELECT name FROM d1_migrations")}
        for path in sorted(Path(migrations_dir).glob("*.sql")):
            if path.name in done:
                continue
            for statement in split_statements(path.read_text(encoding="utf-8")):
                conn.execute(statement)
            conn.execute("INSERT INTO d1_migrations (name) VALUES (?)", (path.name,))
            applied_now.append(path.name)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return applied_now


def run_statement(conn: sqlite3.Connection, statement: dict[str, Any]) -> dict[str, Any]:
    cursor = conn.execute(statement["sql"], statement.get("params", []))
    rows: list[dict[str, Any]] = []
    if cursor.description:
        names = [col[0] for col in cursor.description]
        rows = [dict(zip(names, row)) for row in cursor.fetchall()]
    return {
        "success": True,
        "results": rows,
        "meta": {"changes": max(cursor.rowcount, 0), "last_row_id": cursor.lastrowid or 0},
    }


def handle(conn: sqlite3.Connection, request: dict[str, Any]) -> dict[str, Any]:
    statements = request["statements"]
    if not request.get("batch"):
        return {"id": request["id"], "results": [run_statement(conn, statements[0])]}
    conn.execute("BEGIN IMMEDIATE")
    try:
        results = [run_statement(conn, s) for s in statements]
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return {"id": request["id"], "results": results}


def serve(db_file: str) -> None:
    conn = connect(db_file)
    for line in sys.stdin:
        if not line.strip():
            continue
        request = json.loads(line)
        try:
            reply = handle(conn, request)
        except (sqlite3.Error, KeyError, IndexError, TypeError) as exc:
            reply = {"id": request.get("id"), "error": f"D1_ERROR: {exc}"}
        sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "migrate":
        for name in migrate(argv[2], argv[3]):
            print(f"applied {name}")
        return 0
    if len(argv) == 3 and argv[1] == "serve":
        serve(argv[2])
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
