"""按接口分桶的节流：两次请求之间至少间隔 min_interval 秒。

并发安全：每个 key 一把 asyncio.Lock，锁内完成「读上次时间 → 等待 → 写时间」，
否则并发调用会同时读到旧时间、同时放行（一次工具调用可能并发请求多个端点）。
"""

from __future__ import annotations

import asyncio

from ..kernel.clock import Clock


class Throttle:
    def __init__(self, clock: Clock, *, min_interval: float = 0.8) -> None:
        self._clock = clock
        self._interval = min_interval
        self._last: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def wait(self, key: str) -> None:
        async with self._lock(key):
            last = self._last.get(key)
            now = self._clock.now()
            if last is not None:
                gap = now - last
                if gap < self._interval:
                    await self._clock.sleep(self._interval - gap)
            self._last[key] = self._clock.now()

    def last_seen(self, key: str) -> float | None:
        return self._last.get(key)
