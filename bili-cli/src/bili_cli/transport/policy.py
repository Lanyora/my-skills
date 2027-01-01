"""调用策略：一次请求的限速键、读写类型、缓存 TTL、预算与重试。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Policy:
    key: str                                  # 限速/熔断桶，如 video.info
    kind: Literal["read", "write"] = "read"
    ttl: int = 0                              # >0 才缓存（秒）
    cost: int = 1
    retries: int = 0                          # 写操作强制 0
    timeout: float | None = None              # None 用 Transport 的默认超时

    def __post_init__(self) -> None:
        if self.kind == "write" and self.retries:
            raise ValueError("写操作禁止自动重试：超时可能已发出，重试会重复提交")
