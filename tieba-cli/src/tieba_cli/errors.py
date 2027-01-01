"""统一错误模型。

命令层永远不向上抛异常：所有失败都转换成 ``{"ok": false, "error": {...}}``
（见 :func:`tieba_cli.render.render_error`）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# 只读与通用错误码。
CRED_MISSING = "CRED_MISSING"
INVALID_TARGET = "INVALID_TARGET"
INVALID_ARGUMENT = "INVALID_ARGUMENT"
NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
FORUM_NOT_FOUND = "FORUM_NOT_FOUND"
THREAD_NOT_FOUND = "THREAD_NOT_FOUND"
#: 帖子被删/隐藏/无楼可读时统一返回。
THREAD_UNAVAILABLE = "THREAD_UNAVAILABLE"
USER_NOT_FOUND = "USER_NOT_FOUND"
#: 匿名全站搜索返回空列表（blank_type=1）时返回，而不是当成“没有结果”。
LOGIN_REQUIRED = "LOGIN_REQUIRED"
EMPTY_RESULT = "EMPTY_RESULT"
NETWORK_ERROR = "NETWORK_ERROR"
NETWORK_TIMEOUT = "NETWORK_TIMEOUT"
TIEBA_ERROR = "TIEBA_ERROR"
HOT_UNAVAILABLE = "HOT_UNAVAILABLE"
INTERNAL_ERROR = "INTERNAL_ERROR"

# 写通道错误码。
#: 本地限频触发（自带 retry_after 秒数）。
RATE_LIMITED = "RATE_LIMITED"
#: 内容校验不通过（空/超长/含 Markdown）。
CONTENT_REJECTED = "CONTENT_REJECTED"
#: 上游写接口返回业务错误。
UPSTREAM_ERROR = "UPSTREAM_ERROR"

# 安全闸错误码。
#: 待发内容里出现凭据 / 本地路径，出站前拦下（一个字都不会发）。
OUTBOUND_BLOCKED = "OUTBOUND_BLOCKED"
#: 风控熔断中：撞过 403/412/429/验证码，暂停期内不发任何写请求。
RISK_PAUSED = "RISK_PAUSED"
#: 回执有成功码但没有新 id，回读也未能唯一定位；可能已发出，不要重发。
RESULT_UNKNOWN = "RESULT_UNKNOWN"
#: 该能力没有可用通道（如发主题帖只有 BDUSS 通道，而没配 bduss）。
CHANNEL_UNAVAILABLE = "CHANNEL_UNAVAILABLE"
#: 要删的内容不是本账号发的；只支持删自己的内容。
NOT_AUTHOR = "NOT_AUTHOR"


@dataclass(slots=True)
class ToolError(Exception):
    """面向命令行调用方的结构化错误。"""

    code: str
    message: str
    retryable: bool = False
    details: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:  # pragma: no cover - 仅用于日志
        return f"{self.code}: {self.message}"

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.details:
            payload["details"] = self.details
        return payload


def cred_missing(channel: str) -> ToolError:
    """写通道缺少凭据时的标准错误。"""

    return ToolError(
        code=CRED_MISSING,
        message=(
            f"{channel} 通道缺少凭据：请先配置 tb_token（官方 claw 通道）"
            "或 bduss（任意吧写入）。可用 `tieba auth import` 导入。"
        ),
        retryable=False,
        details={"channel": channel},
    )
