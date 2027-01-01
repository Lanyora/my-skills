"""官方 claw 写通道（TB_TOKEN）。

接口（2026-11 官方 Skill 文档）：

* 发评论 ``POST /c/c/claw/addPost``，Header ``Authorization`` 里放 TB_TOKEN，
  body ``{"content": "...", "thread_id": 123}``；
* 点赞 ``POST /c/c/claw/opAgree``，
  body ``{"thread_id": 123, "obj_type": 3, "op_type": 0|1}``（3=主帖，0=赞/1=取消）。

错误约定：

* HTTP 429 → ``RATE_LIMITED``（带 ``retry_after``，优先取 body 的
  ``retry_after_seconds``，其次 ``Retry-After`` 头）；
* 业务错误 → HTTP 200 + ``{"errno": 110003, "errmsg": "..."}`` → ``UPSTREAM_ERROR``；
  ``errno=4`` 视为帖子不可用 → ``THREAD_UNAVAILABLE``。

安全：token 只放在请求头里，任何日志/异常/返回都不打印原文（只允许打码）。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..errors import (
    NETWORK_ERROR,
    RATE_LIMITED,
    THREAD_UNAVAILABLE,
    UPSTREAM_ERROR,
    ToolError,
)

LOGGER = logging.getLogger("tieba_cli.claw")

BASE_URL = "https://tieba.baidu.com"
ADD_POST_PATH = "/c/c/claw/addPost"
OP_AGREE_PATH = "/c/c/claw/opAgree"

#: aiotieba / 贴吧通用：errno=4 表示帖子不存在或已删除。
_ERRNO_THREAD_UNAVAILABLE = 4


@dataclass(slots=True)
class ClawResult:
    """一次成功写操作的结果。"""

    errno: int = 0
    thread_id: int = 0
    post_id: int = 0
    data: dict[str, Any] = field(default_factory=dict)


def _mask(token: str) -> str:
    return f"{token[:4]}…(len={len(token)})" if token else ""


def _json_or_empty(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def parse_response(response: httpx.Response) -> dict[str, Any]:
    """把 claw 响应翻译成 ``data``；失败抛 :class:`ToolError`。"""

    if response.status_code == 429:
        payload = _json_or_empty(response)
        retry_after = payload.get("retry_after_seconds")
        if retry_after is None:
            retry_after = response.headers.get("Retry-After", 60)
        try:
            retry_after = int(float(retry_after))
        except (TypeError, ValueError):
            retry_after = 60
        raise ToolError(
            RATE_LIMITED,
            f"官方通道限频：请在 {retry_after}s 后重试",
            retryable=True,
            details={"retry_after": max(1, retry_after), "channel": "claw"},
        )

    payload = _json_or_empty(response)
    if response.status_code >= 500:
        raise ToolError(
            UPSTREAM_ERROR,
            f"claw 服务端错误 HTTP {response.status_code}",
            retryable=True,
            details={"status": response.status_code},
        )
    if response.status_code >= 400:
        raise ToolError(
            UPSTREAM_ERROR,
            f"claw 请求被拒绝 HTTP {response.status_code}",
            retryable=False,
            details={"status": response.status_code},
        )

    errno = int(payload.get("errno") or 0)
    if errno:
        message = str(payload.get("errmsg") or payload.get("error_msg") or "未知错误")
        if errno == _ERRNO_THREAD_UNAVAILABLE:
            raise ToolError(
                THREAD_UNAVAILABLE,
                f"帖子不可用（errno={errno}）：{message}",
                retryable=False,
                details={"errno": errno, "channel": "claw"},
            )
        raise ToolError(
            UPSTREAM_ERROR,
            f"claw 业务错误 errno={errno}：{message}",
            retryable=False,
            details={"errno": errno, "channel": "claw"},
        )
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


class ClawClient:
    """一个 token 对应一个轻量客户端（按需创建、用完即关）。"""

    def __init__(
        self,
        token: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 15.0,
        base_url: str = BASE_URL,
    ) -> None:
        if not token:
            raise ToolError("CRED_MISSING", "claw 通道缺少 tb_token", retryable=False)
        self._token = token
        self._transport = transport
        self._timeout = timeout
        self._base_url = base_url
        self._client: httpx.AsyncClient | None = None

    @property
    def masked_token(self) -> str:
        return _mask(self._token)

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                transport=self._transport,
                # 不走系统代理：代理可能让到 tieba 的握手超时
                trust_env=False,
                headers={
                    "Authorization": self._token,
                    "Content-Type": "application/json",
                    "User-Agent": "tieba-cli/0.1",
                },
            )
        return self._client

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        client = await self._get_client()
        last: Exception | None = None
        for attempt in range(2):
            try:
                response = await client.post(path, json=payload)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as err:
                # TLS 握手/连接在部分网络下会瞬时失败，重试一次
                last = err
                if attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
            except httpx.HTTPError as err:
                raise ToolError(
                    NETWORK_ERROR,
                    f"claw 请求失败：{type(err).__name__}",
                    retryable=True,
                    details={"channel": "claw"},
                ) from err
            else:
                return parse_response(response)
        raise ToolError(
            NETWORK_ERROR,
            f"claw 请求失败：{type(last).__name__ if last else 'unknown'}",
            retryable=True,
            details={"channel": "claw", "attempts": 2},
        ) from last

    async def add_post(self, thread_id: int, content: str) -> ClawResult:
        """回复主题帖（暂不支持楼中楼回复）。"""

        data = await self._post(ADD_POST_PATH, {"content": content, "thread_id": int(thread_id)})
        return ClawResult(
            thread_id=int(data.get("thread_id") or thread_id),
            post_id=int(data.get("post_id") or 0),
            data=data,
        )

    async def op_agree(self, thread_id: int, *, obj_type: int = 3, op_type: int = 0) -> ClawResult:
        """点赞 / 取消点赞。``obj_type=3`` 是主帖。"""

        data = await self._post(
            OP_AGREE_PATH,
            {"thread_id": int(thread_id), "obj_type": int(obj_type), "op_type": int(op_type)},
        )
        return ClawResult(thread_id=int(thread_id), data=data)


__all__ = ["ClawClient", "ClawResult", "parse_response", "ADD_POST_PATH", "OP_AGREE_PATH"]
