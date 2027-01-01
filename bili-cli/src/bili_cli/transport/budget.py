"""读写预算：滑动窗口计数，超额时给出「多久后恢复」。"""

from __future__ import annotations

from ..kernel.clock import Clock
from ..kernel.errors import budget_exhausted

HOUR = 3600.0
DAY = 86400.0


class Budget:
    def __init__(
        self,
        clock: Clock,
        *,
        read_per_hour: int = 600,
        read_per_day: int = 3000,
        write_per_hour: int = 12,
        write_per_day: int = 30,
    ) -> None:
        self._clock = clock
        self._limits = {
            ("read", "hour"): read_per_hour,
            ("read", "day"): read_per_day,
            ("write", "hour"): write_per_hour,
            ("write", "day"): write_per_day,
        }
        self._marks: dict[str, list[float]] = {"read": [], "write": []}

    def _window(self, kind: str, span: float) -> list[float]:
        cutoff = self._clock.now() - span
        marks = [t for t in self._marks[kind] if t > cutoff]
        self._marks[kind] = marks
        return marks

    def consume(self, kind: str, cost: int = 1) -> None:
        now = self._clock.now()
        for window, span in (("hour", HOUR), ("day", DAY)):
            marks = self._window(kind, span)
            limit = self._limits[(kind, window)]
            if len(marks) + cost > limit:
                retry_after = int(marks[0] + span - now) if marks else int(span)
                raise budget_exhausted(kind, max(retry_after, 1))
        self._marks[kind].extend([now] * cost)

    def remaining(self, kind: str) -> dict[str, int]:
        return {
            window: self._limits[(kind, window)] - len(self._window(kind, span))
            for window, span in (("hour", HOUR), ("day", DAY))
        }
