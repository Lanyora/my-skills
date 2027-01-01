"""SQLite 连接与建表。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_FILE = Path(__file__).with_name("schema.sql")


def connect(path: str | Path) -> sqlite3.Connection:
    target = Path(path)
    if str(target) != ":memory:":
        target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))
    # v1 → v2：老库补 target_name 列（CREATE TABLE IF NOT EXISTS 不会改已有表）
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(audit_ctx)")}
    if "target_name" not in columns:
        conn.execute("ALTER TABLE audit_ctx ADD COLUMN target_name TEXT")
    conn.execute("INSERT OR REPLACE INTO schema_meta(key, value) VALUES ('schema_version', '2')")
    conn.commit()


def schema_version(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    return row["value"] if row else "0"
