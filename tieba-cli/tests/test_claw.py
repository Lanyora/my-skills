"""claw 客户端单测：全部走 httpx.MockTransport，不碰真网。"""

from __future__ import annotations

import json

import httpx
import pytest

from tieba_cli.errors import NETWORK_ERROR, RATE_LIMITED, THREAD_UNAVAILABLE, UPSTREAM_ERROR, ToolError
from tieba_cli.gateway.claw import ADD_POST_PATH, OP_AGREE_PATH, ClawClient

TOKEN = "abcd1234567890"


def make_client(handler) -> ClawClient:
    return ClawClient(TOKEN, transport=httpx.MockTransport(handler))


async def test_add_post_success_sends_expected_request() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("Authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"errno": 0, "data": {"thread_id": 42, "post_id": 456}})

    client = make_client(handler)
    try:
        result = await client.add_post(42, "+3")
    finally:
        await client.close()

    assert seen["path"] == ADD_POST_PATH
    assert seen["auth"] == TOKEN
    assert seen["body"] == {"content": "+3", "thread_id": 42}
    assert result.post_id == 456
    assert result.thread_id == 42


async def test_op_agree_payload() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"errno": 0, "data": {}})

    client = make_client(handler)
    try:
        await client.op_agree(42, obj_type=3, op_type=1)
    finally:
        await client.close()

    assert seen["path"] == OP_AGREE_PATH
    assert seen["body"] == {"thread_id": 42, "obj_type": 3, "op_type": 1}


async def test_http_429_maps_to_rate_limited_with_retry_after() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"errno": 429, "retry_after_seconds": 37})

    client = make_client(handler)
    try:
        with pytest.raises(ToolError) as excinfo:
            await client.add_post(1, "hi")
    finally:
        await client.close()

    err = excinfo.value
    assert err.code == RATE_LIMITED
    assert err.retryable is True
    assert err.details["retry_after"] == 37


async def test_http_429_falls_back_to_retry_after_header() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "12"}, text="too many")

    client = make_client(handler)
    try:
        with pytest.raises(ToolError) as excinfo:
            await client.add_post(1, "hi")
    finally:
        await client.close()

    assert excinfo.value.code == RATE_LIMITED
    assert excinfo.value.details["retry_after"] == 12


async def test_business_errno_maps_to_upstream_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errno": 110003, "errmsg": "内容包含敏感词"})

    client = make_client(handler)
    try:
        with pytest.raises(ToolError) as excinfo:
            await client.add_post(1, "hi")
    finally:
        await client.close()

    err = excinfo.value
    assert err.code == UPSTREAM_ERROR
    assert err.details["errno"] == 110003
    assert "敏感词" in err.message


async def test_errno_4_maps_to_thread_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errno": 4, "errmsg": "贴子可能已被删除"})

    client = make_client(handler)
    try:
        with pytest.raises(ToolError) as excinfo:
            await client.add_post(1, "hi")
    finally:
        await client.close()

    assert excinfo.value.code == THREAD_UNAVAILABLE


async def test_network_error_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    client = make_client(handler)
    try:
        with pytest.raises(ToolError) as excinfo:
            await client.add_post(1, "hi")
    finally:
        await client.close()

    assert excinfo.value.code == NETWORK_ERROR
    assert excinfo.value.retryable is True


class _FlakyTransport(httpx.AsyncBaseTransport):
    """前 ``failures`` 次连接直接失败，之后成功。"""

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.calls <= self.failures:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, json={"errno": 0, "data": {"thread_id": 42, "post_id": 456}})


async def test_connect_error_is_retried_once() -> None:
    transport = _FlakyTransport(failures=1)
    client = ClawClient(TOKEN, transport=transport)
    try:
        result = await client.add_post(42, "+3")
    finally:
        await client.close()

    assert transport.calls == 2
    assert result.post_id == 456


async def test_connect_error_twice_reports_attempts() -> None:
    transport = _FlakyTransport(failures=2)
    client = ClawClient(TOKEN, transport=transport)
    try:
        with pytest.raises(ToolError) as excinfo:
            await client.add_post(42, "+3")
    finally:
        await client.close()

    assert excinfo.value.code == NETWORK_ERROR
    assert excinfo.value.details["attempts"] == 2


async def test_empty_token_is_rejected() -> None:
    with pytest.raises(ToolError) as excinfo:
        ClawClient("")
    assert excinfo.value.code == "CRED_MISSING"
