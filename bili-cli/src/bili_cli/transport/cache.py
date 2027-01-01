"""端点结果缓存：只缓存静态元信息；键由 L2 构造（已去掉签名参数）。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Protocol


class Cache(Protocol):
    def get(self, key: str) -> dict[str, Any] | None: ...
    def set(self, key: str, value: dict[str, Any], ttl: int) -> None: ...
    def invalidate_prefix(self, prefix: str) -> int: ...


class MemoryCache:
    def __init__(self) -> None:
        self._data: dict[str, tuple[float, dict[str, Any]]] = {}

    def get(self, key: str) -> dict[str, Any] | None:
        import time

        item = self._data.get(key)
        if not item:
            return None
        expires, value = item
        if expires < time.time():
            self._data.pop(key, None)
            return None
        return value

    def set(self, key: str, value: dict[str, Any], ttl: int) -> None:
        import time

        self._data[key] = (time.time() + ttl, value)

    def invalidate_prefix(self, prefix: str) -> int:
        doomed = [k for k in self._data if k.startswith(prefix)]
        for key in doomed:
            self._data.pop(key, None)
        return len(doomed)


class SqliteCache:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def get(self, key: str) -> dict[str, Any] | None:
        import time

        row = self._conn.execute("SELECT value, expires_at FROM cache WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        if row["expires_at"] < time.time():
            self._conn.execute("DELETE FROM cache WHERE key=?", (key,))
            self._conn.commit()
            return None
        return json.loads(row["value"])

    def set(self, key: str, value: dict[str, Any], ttl: int) -> None:
        import time

        self._conn.execute(
            "INSERT INTO cache(key, value, expires_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, expires_at=excluded.expires_at",
            (key, json.dumps(value, ensure_ascii=False), time.time() + ttl),
        )
        self._conn.commit()

    def invalidate_prefix(self, prefix: str) -> int:
        cur = self._conn.execute("DELETE FROM cache WHERE key LIKE ?", (prefix + "%",))
        self._conn.commit()
        return cur.rowcount
