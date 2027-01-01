"""统一错误类型与上游异常映射。

L1 只认 HTTP / SDK 层的失败信号；业务语义（如「字幕不存在」）由 L2 抛。
错误信封固定为 ``{ok: false, code, message, next}``，``next`` 是给模型的修复指令。
"""

from __future__ import annotations

import asyncio
from typing import Any

# B 站风控与「别再试了」类错误码：退避，不重试
RISK_CODES = frozenset({-412, -352, -799, -509, -10403, -401})
# 明确可重试的上游错误
RETRYABLE_CODES = frozenset({-500, -503, -504})


class BiliError(Exception):
    """所有对外错误的唯一形态。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        next: str | None = None,
        http_status: int | None = None,
        retryable: bool = False,
        risk_control: bool = False,
        sent: bool = True,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.next = next
        self.http_status = http_status
        self.retryable = retryable
        self.risk_control = risk_control
        self.sent = sent            # False = 请求根本没发出去（熔断/预算/幂等）
        self.detail = detail or {}

    def __str__(self) -> str:  # pragma: no cover - 仅日志用
        return f"{self.code}: {self.message}"

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "code": self.code,
            "message": self.message,
        }
        if self.next:
            payload["next"] = self.next
        for key in ("op_id", "idem_key"):
            if key in self.detail:
                payload[key] = self.detail[key]
        return payload


def invalid_input(message: str, *, next: str | None = None) -> BiliError:
    return BiliError("invalid_input", message, next=next)


def not_found(message: str, *, next: str | None = None) -> BiliError:
    return BiliError("not_found", message, next=next)


def not_logged_in(*, next: str = "先调用 auth_status 查看登录态，或扫码登录后重试") -> BiliError:
    return BiliError("not_logged_in", "当前没有可用凭证", next=next)


def budget_exhausted(kind: str, retry_after_s: int) -> BiliError:
    return BiliError(
        "budget_exhausted",
        f"{kind} 预算已用完",
        next=f"{max(retry_after_s, 1)} 秒后再试，或调低调用频率",
        sent=False,
    )


def breaker_open(until_ts: float) -> BiliError:
    return BiliError(
        "rate_limited",
        "上游风控退避中",
        next=f"约 {max(int(until_ts), 1)} 秒后恢复；期间可读缓存",
        risk_control=True,
        sent=False,
    )


def duplicate_operation(op_id: str) -> BiliError:
    return BiliError(
        "duplicate_operation",
        "同一操作已提交过",
        next=f"已记录为 {op_id}，不要重复提交；需要核对时查审计台账",
        sent=False,
    )


def from_exception(exc: BaseException) -> BiliError:
    """把 SDK / 网络异常折叠成 BiliError。

    用鸭子类型而不是 import SDK 异常类：kernel 必须保持叶子，不依赖 bilibili_api。
    """
    if isinstance(exc, BiliError):
        return exc

    code = getattr(exc, "code", None)
    if isinstance(code, int):
        if code == -101:
            return not_logged_in(next="该接口需要登录：先扫码登录，或提供 credential.json")
        risk = code in RISK_CODES
        raw_msg = getattr(exc, "message", None) or str(exc) or f"B站返回 {code}"
        return BiliError(
            "risk_control" if risk else "upstream_error",
            str(raw_msg),
            next="触发风控，退避后再试，不要连续重发" if risk else None,
            retryable=code in RETRYABLE_CODES,
            risk_control=risk,
            detail={"upstream_code": code},
        )

    name = type(exc).__name__
    if name.startswith("Credential") or "NoSessdata" in name:
        return not_logged_in(next="该接口需要登录：先扫码登录，或提供 credential.json")
    if name.endswith("TimeoutException") or name.endswith("Timeout"):
        return BiliError("upstream_error", f"请求超时：{exc}", retryable=True, detail={"cause": "timeout"})

    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return BiliError("upstream_error", "请求超时", retryable=True, detail={"cause": "timeout"})
    if isinstance(exc, (ConnectionError, OSError)):
        return BiliError("upstream_error", f"网络错误：{exc}", retryable=True, detail={"cause": "network"})

    # SDK 的 NetworkException 只有 .status（HTTP 码），没有 .code；
    # httpx 的 HTTPStatusError 只有 .response.status_code。两种都认。
    status = getattr(exc, "status", None)
    if not isinstance(status, int):
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
    if isinstance(status, int) and 100 <= status <= 599:
        msg = getattr(exc, "msg", None) or getattr(exc, "message", None) or str(exc)
        if status in (412, 429) or status in RISK_CODES:
            return BiliError(
                "risk_control",
                str(msg),
                next="触发风控，退避后再试，不要连续重发",
                http_status=status,
                risk_control=True,
            )
        if status >= 500:
            return BiliError(
                "upstream_error", str(msg), http_status=status, retryable=True,
                detail={"cause": "http", "status": status},
            )
        if status == 404:
            return BiliError("not_found", str(msg), http_status=status)
        if status == 401:
            return not_logged_in(next="凭证已过期：重新登录或更新 credential.json")
        if status == 403:
            return BiliError(
                "upstream_error", str(msg), http_status=status,
                next="可能是权限或风控，稍后再试；持续 403 就换接口或停手",
            )
        return BiliError("upstream_error", str(msg), http_status=status)

    return BiliError("internal_error", f"{type(exc).__name__}: {exc}")
