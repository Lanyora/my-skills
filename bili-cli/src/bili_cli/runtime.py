"""运行时装配：配置 → 数据库 → L1，全进程单例。

同一进程内的并发工具调用共享同一份缓存与熔断，
否则并发一开，节流形同虚设。
"""

from __future__ import annotations

import sqlite3
from functools import lru_cache

from .kernel import config as config_mod
from .kernel.clock import Clock, RealClock
from .kernel import logging as log_mod
from .store import db, watch
from .store.audit import AuditLedger
from .transport import Budget, Breaker, SqliteCache, Throttle, Transport

logger = log_mod.get("runtime")


class Runtime:
    def __init__(
        self,
        *,
        cfg: config_mod.Config | None = None,
        conn: sqlite3.Connection | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.config = cfg or config_mod.load()
        self.conn = conn or db.connect(config_mod.db_path())
        db.init_schema(self.conn)
        self.clock = clock or RealClock()
        self.transport = Transport(
            clock=self.clock,
            throttle=Throttle(self.clock, min_interval=self.config.transport.min_interval),
            budget=Budget(
                self.clock,
                read_per_hour=self.config.transport.read_per_hour,
                read_per_day=self.config.transport.read_per_day,
                write_per_hour=self.config.transport.write_per_hour,
                write_per_day=self.config.transport.write_per_day,
            ),
            breaker=Breaker(self.clock),
            cache=SqliteCache(self.conn),
            default_timeout=self.config.transport.timeout,
        )
        self.audit = AuditLedger(self.conn, self.clock)

    def record_call(
        self,
        *,
        tool: str,
        kind: str,
        bvid: str | None = None,
        cid: str | None = None,
        page: int | None = None,
        ok: bool = True,
        ms: int = 0,
        chars: int = 0,
    ) -> None:
        """读调用日志：失败不影响主流程。"""
        try:
            watch.log_call(
                self.conn,
                ts_ms=int(self.clock.now() * 1000),
                tool=tool,
                kind=kind,
                bvid=bvid,
                cid=cid,
                page=page,
                ok=ok,
                ms=ms,
                chars=chars,
            )
        except Exception as exc:  # 日志永远不能打断业务
            logger.warning("记录调用日志失败：%s", exc)


@lru_cache(maxsize=1)
def get() -> Runtime:
    return Runtime()


def reset() -> None:
    """测试用：清掉单例。"""
    get.cache_clear()
