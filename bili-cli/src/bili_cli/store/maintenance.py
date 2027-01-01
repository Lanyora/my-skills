"""维护入口：一次跑完「过期审批清扫」+「超时 pending 审计清扫」。

cron / Windows 任务计划只需要一条命令：`bili maintenance --minutes 30`。
先用 `--dry-run` 看预计影响多少行，再实跑。

注意：底层的 `approvals.expire` 与 `AuditLedger.sweep_pending` 各自提交事务，
所以这里提供的是「单一入口」而不是跨表事务；两者都幂等，失败后重跑安全。
"""

from __future__ import annotations

import sqlite3

from . import approvals
from .audit import AuditLedger

DEFAULT_MINUTES = 30
MAX_MINUTES = 525_600  # 1 年；远大于任何保留期，同时避免 cutoff 溢出 SQLite INTEGER
MS_PER_MINUTE = 60_000

# ⚠ 下面两条 COUNT 是 `approvals.expire` 与 `AuditLedger.sweep_pending` 中
# UPDATE WHERE 谓词的手写镜像。只要改动任一底层谓词（状态集合、NULL 判断、
# `<` / `<=`、附加过滤条件），就必须同步修改这里，并补一条
# 「dry-run 计数 == 同一 seed 实跑 rowcount」的边界测试；否则 dry-run 会虚报
# 或漏报，而实跑仍是正确的。
_COUNT_EXPIRED_APPROVALS = (
    "SELECT COUNT(*) FROM approval_queue "
    "WHERE status='pending' AND expires_at IS NOT NULL AND expires_at < ?"
)
_COUNT_STALE_PENDING = "SELECT COUNT(*) FROM audit_op WHERE status='pending' AND ts < ?"


def validate_minutes(minutes: int) -> None:
    """CLI 与 run 共用：minutes 必须落在 [1, MAX_MINUTES]。

    CLI 在打开数据库之前调用它，非法参数不会碰库；run 再校验一次兜底。
    """
    if minutes < 1 or minutes > MAX_MINUTES:
        raise ValueError(f"minutes 必须在 1..{MAX_MINUTES} 之间，收到 {minutes!r}")


def _cutoff_ms(now_ms: int, minutes: int) -> int:
    return now_ms - minutes * MS_PER_MINUTE


def preview(
    conn: sqlite3.Connection,
    *,
    now_ms: int,
    minutes: int = DEFAULT_MINUTES,
) -> dict[str, int | bool]:
    """只统计会被改的行数，不写库（两条 SELECT COUNT）。

    CLI 的 `--dry-run` 用只读连接调用它，因此不会触发建库 / schema 初始化。
    """
    validate_minutes(minutes)
    cutoff = _cutoff_ms(now_ms, minutes)
    expired = conn.execute(_COUNT_EXPIRED_APPROVALS, (now_ms,)).fetchone()[0]
    swept = conn.execute(_COUNT_STALE_PENDING, (cutoff,)).fetchone()[0]
    return {
        "would_expire": int(expired),
        "would_sweep": int(swept),
        "minutes": minutes,
        "dry_run": True,
    }


def run(
    conn: sqlite3.Connection,
    ledger: AuditLedger,
    *,
    now_ms: int,
    minutes: int = DEFAULT_MINUTES,
    dry_run: bool = False,
) -> dict[str, int | bool]:
    """清扫一次。

    - ``minutes`` 必须在 [1, MAX_MINUTES]，否则抛 ValueError（CLI 转 invalid_input）。
    - ``dry_run=True``：委托 ``preview`` 只做 SELECT COUNT，不写库；返回
      ``would_expire`` / ``would_sweep``，语义是「实跑会改多少行」。
    - 实跑：先 `approvals.expire`，再 `ledger.sweep_pending`；返回
      ``approvals_expired`` / ``audit_swept``。

    ``minutes`` 只影响审计 pending 的超时判定；审批是否过期由行内
    ``expires_at`` 自己决定。
    """
    validate_minutes(minutes)
    if dry_run:
        return preview(conn, now_ms=now_ms, minutes=minutes)

    cutoff = _cutoff_ms(now_ms, minutes)
    expired = approvals.expire(conn, now_ms=now_ms)
    swept = ledger.sweep_pending(older_than_ms=cutoff, now_ms=now_ms)
    return {
        "approvals_expired": expired,
        "audit_swept": swept,
        "minutes": minutes,
        "dry_run": False,
    }
