"""风控熔断：撞到 403/412/429 或百度安全验证页后，暂停所有写请求。

背景：撞一次风控后继续重试，会不断刷新 30 分钟熔断，甚至把设备封几天。
所以这里的状态机只有一个方向——**撞一次就停，等够时间再放行**。

约定：

* 状态落盘为 JSON，字段 ``paused_until`` / ``reason`` / ``code`` / ``tripped_at``；
* 原子写：临时文件 ``<path>.tmp`` + :func:`os.replace`，父目录不存在就建；
* :meth:`BreakerStore.load` 对文件不存在 / 坏 JSON 一律返回空状态，**不抛异常**
  ——熔断状态坏了不能拖垮主流程；
* :meth:`BreakerStore.check` 在暂停期内抛 ``RISK_PAUSED``（``retryable=True``），
  ``details.retry_after`` 是剩余整秒；
* 暂停期内再次 :meth:`BreakerStore.trip` 只取 ``max(旧值, now+minutes)``，
  不会把已有的 ``paused_until`` 缩回去。

只覆盖写通道；读请求不受熔断限制。
"""

from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import RISK_PAUSED, ToolError

#: 默认暂停时长（分钟）。
DEFAULT_MINUTES = 30
#: 环境变量：覆盖默认暂停时长（非法值忽略）。
BREAKER_MINUTES_ENV = "TIEBA_BREAKER_MINUTES"
#: ``reason`` 落盘时的最大长度，避免把整段响应体写进状态文件。
_MAX_REASON = 200


@dataclass(slots=True)
class BreakerState:
    """一次熔断的持久化状态；``paused_until == 0`` 表示未暂停。"""

    paused_until: float = 0.0
    reason: str = ""
    code: int = 0
    tripped_at: float = 0.0


def _env_minutes(name: str) -> int | None:
    """读环境变量里的分钟数；空/非数字/非正数返回 ``None``（忽略）。"""

    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def _positive_minutes(value: Any, default: int = DEFAULT_MINUTES) -> int:
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return default
    return minutes if minutes > 0 else default


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _safe_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


class BreakerStore:
    """熔断状态文件的读写与判定。"""

    def __init__(
        self,
        path: Path | str,
        *,
        minutes: int = DEFAULT_MINUTES,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path)
        self._clock = clock
        # 环境变量优先；非法值忽略，回落构造参数。
        self.minutes = _env_minutes(BREAKER_MINUTES_ENV) or _positive_minutes(minutes)

    # ------------------------------------------------------------ 内部辅助

    def _now(self, now: float | None) -> float:
        return _safe_float(self._clock()) if now is None else _safe_float(now)

    @property
    def _tmp_path(self) -> Path:
        return Path(f"{self.path}.tmp")

    # ------------------------------------------------------------ 持久化

    def load(self) -> BreakerState:
        """读取状态；文件不存在 / 坏 JSON / 字段类型不对都当成空状态。"""

        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return BreakerState()
        if not isinstance(raw, dict):
            return BreakerState()
        return BreakerState(
            paused_until=_safe_float(raw.get("paused_until")),
            reason=str(raw.get("reason") or "")[:_MAX_REASON],
            code=_safe_int(raw.get("code")),
            tripped_at=_safe_float(raw.get("tripped_at")),
        )

    def save(self, state: BreakerState) -> None:
        """原子落盘：写 ``<path>.tmp`` 再 ``os.replace``。

        写入失败只做尽力而为（失败静默）：熔断状态写不进去不应该让一次正常
        写请求崩掉，这与 :meth:`load` 的"坏了不能拖垮主流程"是同一原则。
        """

        payload = json.dumps(
            {
                "paused_until": state.paused_until,
                "reason": state.reason,
                "code": state.code,
                "tripped_at": state.tripped_at,
            },
            ensure_ascii=False,
            indent=2,
        )
        tmp = self._tmp_path
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:  # pragma: no cover - 尽力而为
                pass

    # ------------------------------------------------------------ 状态机

    def check(self, now: float | None = None) -> None:
        """暂停期内抛 ``RISK_PAUSED``；已到期或从未熔断则直接返回。"""

        current = self._now(now)
        state = self.load()
        remaining = state.paused_until - current
        if remaining <= 0:
            return

        retry_after = max(1, int(math.ceil(remaining)))
        reason = state.reason or "风控触发"
        raise ToolError(
            RISK_PAUSED,
            f"风控熔断中（{reason}）：写操作已暂停，请 {retry_after}s 后再试；"
            "期间不要重试——重试会把熔断时间不断刷新，甚至把设备封几天。",
            retryable=True,
            details={
                "retry_after": retry_after,
                "reason": state.reason,
                "code": state.code,
            },
        )

    def trip(
        self,
        reason: str,
        *,
        code: int = 0,
        now: float | None = None,
        minutes: int | None = None,
    ) -> BreakerState:
        """记录一次熔断并落盘，返回新状态。

        暂停期内再次触发时 ``paused_until`` 取 ``max(旧值, now+minutes)``：
        可以更晚（本来就该等更久），但绝不会被一次更短的 ``minutes`` 缩回去。
        """

        current = self._now(now)
        span_minutes = _positive_minutes(
            self.minutes if minutes is None else minutes, self.minutes
        )
        old = self.load()
        paused_until = max(old.paused_until, current + span_minutes * 60)
        state = BreakerState(
            paused_until=paused_until,
            reason=str(reason or "")[:_MAX_REASON],
            code=_safe_int(code),
            tripped_at=current,
        )
        self.save(state)
        return state

    def resume(self, now: float | None = None) -> None:
        """手动清空熔断并落盘（``now`` 保留给调用方对称传参，不参与状态）。"""

        del now
        self.save(BreakerState())

    def status(self, now: float | None = None) -> dict[str, Any]:
        """对外可展示的熔断快照。"""

        current = self._now(now)
        state = self.load()
        remaining = state.paused_until - current
        paused = remaining > 0
        return {
            "paused": paused,
            "paused_until": state.paused_until,
            "retry_after": max(1, int(math.ceil(remaining))) if paused else 0,
            "reason": state.reason,
            "code": state.code,
        }


__all__ = ["BreakerState", "BreakerStore", "BREAKER_MINUTES_ENV", "DEFAULT_MINUTES"]
