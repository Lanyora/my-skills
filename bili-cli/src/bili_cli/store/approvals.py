"""审批队列：defer_to_approval=true 时把写请求存起来，等 CLI/UI 点允许。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

TTL_SECONDS = 86400


def enqueue(
    conn: sqlite3.Connection,
    *,
    action: str,
    args: dict[str, Any],
    now_ms: int,
    ttl_s: int = TTL_SECONDS,
) -> str:
    approval_id = uuid.uuid4().hex[:16]
    conn.execute(
        """INSERT INTO approval_queue (approval_id, op_payload, created_at, expires_at, status)
           VALUES (?,?,?,?, 'pending')""",
        (
            approval_id,
            json.dumps({"action": action, "args": args}, ensure_ascii=False),
            now_ms,
            now_ms + ttl_s * 1000,
        ),
    )
    conn.commit()
    return approval_id


def get(conn: sqlite3.Connection, approval_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM approval_queue WHERE approval_id = ?", (approval_id,)
    ).fetchone()
    if not row:
        return None
    item = dict(row)
    item["payload"] = json.loads(item.pop("op_payload"))
    return item


def expire(conn: sqlite3.Connection, *, now_ms: int) -> int:
    """把过期仍未处理的审批标 expired。"""
    cur = conn.execute(
        "UPDATE approval_queue SET status='expired', decided_at=?, decided_by='sweeper' "
        "WHERE status='pending' AND expires_at IS NOT NULL AND expires_at < ?",
        (now_ms, now_ms),
    )
    conn.commit()
    return cur.rowcount


def list_all(
    conn: sqlite3.Connection, *, status: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM approval_queue"
    params: list[Any] = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    out = []
    for row in conn.execute(sql, params).fetchall():
        item = dict(row)
        raw = item.pop("op_payload")
        try:
            item["payload"] = json.loads(raw)
        except (TypeError, ValueError):
            item["payload"] = None
            item["payload_error"] = True
        out.append(item)
    return out


def pending(conn: sqlite3.Connection, *, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM approval_queue WHERE status='pending' ORDER BY created_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(item.pop("op_payload"))
        out.append(item)
    return out


def decide(
    conn: sqlite3.Connection,
    approval_id: str,
    *,
    status: str,
    now_ms: int,
    by: str = "cli",
) -> dict[str, Any] | None:
    if status not in ("approved", "rejected", "expired"):
        raise ValueError(f"非法审批状态：{status}")
    cur = conn.execute(
        "UPDATE approval_queue SET status=?, decided_at=?, decided_by=? "
        "WHERE approval_id=? AND status='pending'",
        (status, now_ms, by, approval_id),
    )
    if cur.rowcount == 0:
        conn.rollback()
        return None
    conn.commit()
    return get(conn, approval_id)


def fail(
    conn: sqlite3.Connection, approval_id: str, *, now_ms: int, by: str = "cli:error"
) -> bool:
    """审批已 approved 但执行失败时改判 rejected（decide 只处理 pending）。"""
    cur = conn.execute(
        "UPDATE approval_queue SET status='rejected', decided_at=?, decided_by=? "
        "WHERE approval_id=? AND status='approved'",
        (now_ms, by, approval_id),
    )
    if cur.rowcount == 0:
        conn.rollback()
        return False
    conn.commit()
    return True
