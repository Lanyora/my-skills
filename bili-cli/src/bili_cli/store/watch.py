"""读调用日志与浏览历史 rollup。

call_log 只留 90 天；watch_daily 永久。即使原始日志被清，
「哪天看过哪个视频、几次、首末时间」仍然可查。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ..kernel.ids import to_id


def log_call(
    conn: sqlite3.Connection,
    *,
    ts_ms: int,
    tool: str,
    kind: str,
    bvid: str | None = None,
    cid: str | None = None,
    page: int | None = None,
    args_hash: str | None = None,
    ok: bool = True,
    ms: int = 0,
    chars: int = 0,
) -> None:
    conn.execute(
        """INSERT INTO call_log (ts, tool, kind, bvid, cid, page, args_hash, ok, ms, chars)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (ts_ms, tool, kind, to_id(bvid) or None, to_id(cid) or None, page, args_hash, int(ok), ms, chars),
    )
    conn.commit()


def rollup_watch(conn: sqlite3.Connection, day: str) -> int:
    """把某天的 browse 调用聚合成 watch_daily；返回写入的行数。

    day 形如 ``2026-10-30``（本地时区）。
    """
    rows = conn.execute(
        """SELECT bvid, COUNT(*) AS hits, MIN(ts) AS first_ts, MAX(ts) AS last_ts
           FROM call_log
           WHERE kind = 'browse' AND ok = 1 AND bvid IS NOT NULL
             AND date(ts / 1000, 'unixepoch', 'localtime') = ?
           GROUP BY bvid""",
        (day,),
    ).fetchall()
    for row in rows:
        conn.execute(
            """INSERT INTO watch_daily (date, bvid, hits, first_ts, last_ts)
               VALUES (?,?,?,?,?)
               ON CONFLICT(date, bvid) DO UPDATE SET
                 hits = excluded.hits,
                 first_ts = excluded.first_ts,
                 last_ts = excluded.last_ts""",
            (day, row["bvid"], row["hits"], row["first_ts"], row["last_ts"]),
        )
    conn.commit()
    return len(rows)


def history(conn: sqlite3.Connection, *, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM watch_daily ORDER BY date DESC, last_ts DESC LIMIT ?", (limit,)
    ).fetchall()
    return [dict(r) for r in rows]


def prune_calls(conn: sqlite3.Connection, *, before_ms: int) -> int:
    cur = conn.execute("DELETE FROM call_log WHERE ts < ?", (before_ms,))
    conn.commit()
    return cur.rowcount
