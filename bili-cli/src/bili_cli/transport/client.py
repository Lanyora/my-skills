"""L1 传输治理：唯一网络出口。

顺序：缓存 → 熔断 → 节流 → 预算 → 执行 → 异常映射 → 回填缓存。
L1 不认识 bvid，也不认识业务；真正的 SDK 调用由 L2 以闭包传入。
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

from ..kernel import errors
from ..kernel.clock import Clock
from ..kernel.errors import BiliError
from . import breaker as breaker_mod
from .budget import Budget
from .cache import Cache
from .policy import Policy
from .throttle import Throttle

RawDict = dict[str, Any]


class Transport:
    def __init__(
        self,
        *,
        clock: Clock,
        throttle: Throttle,
        budget: Budget,
        breaker: breaker_mod.Breaker,
        cache: Cache,
        default_timeout: float = 20.0,
    ) -> None:
        self._clock = clock
        self._throttle = throttle
        self._budget = budget
        self._breaker = breaker
        self._cache = cache
        self._default_timeout = default_timeout
        self._stats = {"calls": 0, "cache_hits": 0, "errors": 0, "retries": 0}

    async def call(
        self,
        policy: Policy,
        fn: Callable[[], Awaitable[RawDict]],
        *,
        cache_key: str | None = None,
    ) -> RawDict:
        if cache_key and policy.ttl:
            try:
                hit = self._cache.get(cache_key)
            except Exception:
                hit = None
            if hit is not None:
                self._stats["cache_hits"] += 1
                return hit

        self._breaker.check(policy.key)
        await self._throttle.wait(policy.key)
        # 并发下第二个调用可能在等锁期间已被第一个填好缓存，二次确认避免击穿
        if cache_key and policy.ttl:
            try:
                hit = self._cache.get(cache_key)
            except Exception:
                hit = None
            if hit is not None:
                self._stats["cache_hits"] += 1
                return hit
        self._budget.consume(policy.kind, policy.cost)

        attempt = 0
        timeout = policy.timeout or self._default_timeout
        while True:
            try:
                data = await asyncio.wait_for(fn(), timeout)
                break
            except BiliError as exc:
                err = exc
            except Exception as exc:  # SDK / 网络异常；CancelledError 不在此列，继续向上抛
                err = errors.from_exception(exc)

            self._stats["errors"] += 1
            if err.risk_control:
                self._breaker.trip(policy.key)
            if err.retryable and attempt < policy.retries:
                attempt += 1
                self._stats["retries"] += 1
                await self._clock.sleep(2 ** (attempt - 1))
                continue
            raise err

        self._stats["calls"] += 1
        self._breaker.record_success(policy.key)
        if cache_key and policy.ttl:
            try:
                self._cache.set(cache_key, data, policy.ttl)
            except Exception:
                # 缓存只缓存可 JSON 化的载荷；对象（如 SDK Danmaku）跳过即可，不能影响调用
                pass
        return data

    def stats(self) -> dict[str, int]:
        return dict(self._stats)

    def invalidate_prefix(self, prefix: str) -> int:
        return self._cache.invalidate_prefix(prefix)

    @property
    def timeout(self) -> float:
        return self._default_timeout
