"""412 熔断：指数退避 5 → 10 → 20 → 30 分钟，退避期内直接拒绝。"""

from __future__ import annotations

from ..kernel.clock import Clock
from ..kernel.errors import breaker_open

DEFAULT_SCHEDULE: tuple[int, ...] = (300, 600, 1200, 1800)


class Breaker:
    def __init__(self, clock: Clock, *, schedule: tuple[int, ...] = DEFAULT_SCHEDULE) -> None:
        self._clock = clock
        self._schedule = schedule
        self._level: dict[str, int] = {}
        self._until: dict[str, float] = {}

    def check(self, key: str) -> None:
        until = self._until.get(key, 0.0)
        now = self._clock.now()
        if now < until:
            raise breaker_open(int(until - now))

    def trip(self, key: str) -> int:
        level = self._level.get(key, 0) + 1
        self._level[key] = level
        wait = self._schedule[min(level - 1, len(self._schedule) - 1)]
        self._until[key] = self._clock.now() + wait
        return wait

    def record_success(self, key: str) -> None:
        self._level.pop(key, None)
        self._until.pop(key, None)

    def state(self, key: str) -> dict[str, float | int]:
        return {
            "level": self._level.get(key, 0),
            "until": self._until.get(key, 0.0),
        }
