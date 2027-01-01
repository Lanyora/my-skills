"""审计台账：两阶段写入记录。

intent → 先落盘 pending（含幂等键与目标 ID）
result → 回填 confirmed / failed / uncertain（含返回 ID）

写端点必须经由 AuditLedger，不允许直接调 store。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Any

from ..kernel.clock import Clock
from ..kernel.errors import duplicate_operation
from ..kernel.ids import to_id

TERMINAL = ("confirmed", "failed", "uncertain")


@dataclass
class OpContext:
    """最小上下文快照：不存完整响应，只存能回答「在哪、回谁、说了什么」的字段。"""

    video_title: str | None = None
    my_text: str | None = None
    parent_author_mid: str | None = None
    parent_author_name: str | None = None
    parent_text: str | None = None
    target_name: str | None = None


class AuditLedger:
    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self._conn = conn
        self._clock = clock

    def _now_ms(self) -> int:
        return int(self._clock.now() * 1000)

    def intent(
        self,
        *,
        action: str,
        target_kind: str,
        target_id: str,
        account_mid: str,
        request: dict[str, Any] | None = None,
        idem_key: str | None = None,
        cid: str | None = None,
        root_id: str | None = None,
        parent_id: str | None = None,
        ctx: OpContext | None = None,
    ) -> str:
        op_id = uuid.uuid4().hex
        try:
            self._conn.execute(
                """INSERT INTO audit_op
                   (op_id, ts, account_mid, action, target_kind, target_id,
                    cid, root_id, parent_id, idem_key, request_json, status)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?, 'pending')""",
                (
                    op_id,
                    self._now_ms(),
                    to_id(account_mid),
                    action,
                    target_kind,
                    to_id(target_id),
                    to_id(cid) or None,
                    to_id(root_id) or None,
                    to_id(parent_id) or None,
                    idem_key,
                    json.dumps(request, ensure_ascii=False) if request is not None else None,
                ),
            )
            if ctx is not None:
                self._conn.execute(
                    """INSERT INTO audit_ctx
                       (op_id, video_title, my_text, parent_author_mid, parent_author_name,
                        parent_text, target_name)
                       VALUES (?,?,?,?,?,?,?)""",
                    (
                        op_id,
                        ctx.video_title,
                        ctx.my_text,
                        to_id(ctx.parent_author_mid) or None,
                        ctx.parent_author_name,
                        ctx.parent_text,
                        ctx.target_name,
                    ),
                )
        except sqlite3.IntegrityError:
            self._conn.rollback()
            if idem_key is None:
                raise
            existing = self._conn.execute(
                "SELECT op_id FROM audit_op WHERE idem_key = ?", (idem_key,)
            ).fetchone()
            raise duplicate_operation(existing["op_id"] if existing else "unknown") from None
        except Exception:
            self._conn.rollback()
            raise

        self._conn.commit()
        return op_id

    def result(
        self,
        op_id: str,
        *,
        status: str,
        code: int | None = None,
        message: str | None = None,
        returned_ids: dict[str, Any] | None = None,
        digest: str | None = None,
    ) -> None:
        if status not in TERMINAL:
            raise ValueError(f"非法终态：{status}")
        cur = self._conn.execute(
            """UPDATE audit_op
               SET status=?, code=?, message=?, returned_ids=?, digest=?
               WHERE op_id=? AND status IN ('pending','uncertain')""",
            (
                status,
                code,
                message,
                json.dumps(returned_ids, ensure_ascii=False) if returned_ids else None,
                digest,
                op_id,
            ),
        )
        if cur.rowcount == 0:
            self._conn.rollback()
            raise ValueError(f"操作 {op_id} 不在 pending/uncertain 状态，拒绝重复回填")
        self._conn.commit()

    def backfill(
        self,
        op_id: str,
        *,
        status: str,
        code: int | None = None,
        message: str | None = None,
        returned_ids: dict[str, Any] | None = None,
        digest: str | None = None,
        by: str = "reconcile",
    ) -> None:
        """对账回填：允许 pending / uncertain → 终态，并记 reconciled_*。"""
        if status not in TERMINAL:
            raise ValueError(f"非法终态：{status}")
        cur = self._conn.execute(
            """UPDATE audit_op
               SET status=?, code=?, message=?, returned_ids=?, digest=?,
                   reconciled_at=?, reconciled_by=?
               WHERE op_id=? AND status IN ('pending','uncertain')""",
            (
                status,
                code,
                message,
                json.dumps(returned_ids, ensure_ascii=False) if returned_ids else None,
                digest,
                self._now_ms(),
                by,
                op_id,
            ),
        )
        if cur.rowcount == 0:
            self._conn.rollback()
            raise ValueError(f"操作 {op_id} 不在 pending/uncertain 状态，无法对账回填")
        self._conn.commit()

    def get(self, op_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            """SELECT o.*, c.video_title, c.my_text, c.parent_author_mid,
                      c.parent_author_name, c.parent_text, c.target_name
               FROM audit_op o LEFT JOIN audit_ctx c ON c.op_id = o.op_id
               WHERE o.op_id = ?""",
            (op_id,),
        ).fetchone()
        return dict(row) if row else None

    def query(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        sql = (
            "SELECT o.*, c.video_title, c.my_text, c.parent_author_mid, "
            "c.parent_author_name, c.parent_text, c.target_name "
            "FROM audit_op o LEFT JOIN audit_ctx c ON c.op_id = o.op_id"
        )
        params: list[Any] = []
        if status:
            sql += " WHERE o.status = ?"
            params.append(status)
        sql += " ORDER BY o.ts DESC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def correct(
        self,
        op_id: str,
        *,
        status: str,
        message: str,
        by: str = "correction",
    ) -> None:
        """人工更正一条已定性的台账（只用于事后发现判断错误）。"""
        if status not in TERMINAL:
            raise ValueError(f"非法终态：{status}")
        cur = self._conn.execute(
            "UPDATE audit_op SET status=?, message=?, reconciled_at=?, reconciled_by=? "
            "WHERE op_id=?",
            (status, message, self._now_ms(), by, op_id),
        )
        if cur.rowcount == 0:
            self._conn.rollback()
            raise ValueError(f"操作 {op_id} 不存在")
        self._conn.commit()

    def find_by_idem(self, idem_key: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            """SELECT o.*, c.video_title, c.my_text, c.parent_author_mid,
                      c.parent_author_name, c.parent_text, c.target_name
               FROM audit_op o LEFT JOIN audit_ctx c ON c.op_id = o.op_id
               WHERE o.idem_key = ? ORDER BY o.ts DESC LIMIT 1""",
            (idem_key,),
        ).fetchone()
        return dict(row) if row else None

    def sweep_pending(self, *, older_than_ms: int, now_ms: int) -> int:
        """把超过时限仍 pending 的记录标 uncertain（结果未知，交人工对账）。"""
        cur = self._conn.execute(
            """UPDATE audit_op
               SET status='uncertain', message=COALESCE(message,'sweeper: pending 超时'),
                   reconciled_at=?, reconciled_by='sweeper'
               WHERE status='pending' AND ts < ?""",
            (now_ms, older_than_ms),
        )
        self._conn.commit()
        return cur.rowcount

    def counts(self) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT status, COUNT(*) AS n FROM audit_op GROUP BY status"
        ).fetchall()
        return {r["status"]: r["n"] for r in rows}
