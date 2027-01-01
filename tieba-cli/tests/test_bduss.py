"""BDUSS 网页端写通道单测（MockTransport，不碰真网）。"""

from __future__ import annotations

import hashlib
import itertools
import tempfile
from pathlib import Path

import httpx
import pytest

from tieba_cli.breaker import BreakerStore
from tieba_cli.errors import RISK_PAUSED, ToolError
from tieba_cli.gateway.bduss import BdussChannel, compute_sign

LOGIN = "http://c.tieba.baidu.com/c/s/login"
APUB = "http://tieba.baidu.com/mo/q/apubpost"

_counter = itertools.count()


def tmp_path_breaker() -> Path:
    """熔断状态文件放在系统临时目录（conftest 已把它指到可写位置），避免污染仓库。"""

    return Path(tempfile.gettempdir()) / f"tieba-breaker-{next(_counter)}.json"


def login_ok() -> httpx.Response:
    return httpx.Response(
        200,
        json={"error_code": "0", "anti": {"tbs": "tbs-value"}, "user": {"name": "nick", "id": 42}},
    )


def make_channel(handler) -> BdussChannel:
    return BdussChannel("fake-bduss", "", transport=httpx.MockTransport(handler))


def test_compute_sign_is_stable() -> None:
    params = {"a": "1", "b": "2"}
    # md5("a=1b=2tiebaclient!!!") 大写
    assert compute_sign(params) == "42961B9881C2D7CB297E9498F9767789"
    assert len(compute_sign(params)) == 32
    assert compute_sign(params) == compute_sign({"b": "2", "a": "1"})


async def test_post_without_pid_returns_unknown() -> None:
    """no=0 但没有 pid 时返回 unknown，交给服务层回读核对。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/c/s/login":
            return login_ok()
        return httpx.Response(200, json={"no": 0, "data": {}})

    channel = make_channel(handler)
    try:
        result = await channel.add_post(123, "+3", kw="python", fid=155829)
    finally:
        await channel.close()

    assert result.post_id == 0
    assert result.unknown is True
    assert result.uid == 42


async def test_risk_no_trips_breaker() -> None:
    """no=271 是风控信号：熔断并抛 RISK_PAUSED，不再当普通业务错误。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/c/s/login":
            return login_ok()
        return httpx.Response(200, json={"no": 271, "error": "发帖太快了"})

    breaker = BreakerStore(tmp_path_breaker(), clock=lambda: 1000.0)
    channel = BdussChannel("fake-bduss", "", transport=httpx.MockTransport(handler), breaker=breaker)
    try:
        with pytest.raises(ToolError) as excinfo:
            await channel.add_post(123, "+3", kw="python", fid=155829)
    finally:
        await channel.close()

    assert excinfo.value.code == RISK_PAUSED
    assert breaker.status(now=1000.0)["paused"] is True


async def test_http_403_trips_breaker() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/c/s/login":
            return login_ok()
        return httpx.Response(403, text="百度安全验证")

    breaker = BreakerStore(tmp_path_breaker(), clock=lambda: 1000.0)
    channel = BdussChannel("fake-bduss", "", transport=httpx.MockTransport(handler), breaker=breaker)
    try:
        with pytest.raises(ToolError) as excinfo:
            await channel.add_post(123, "+3", kw="python", fid=155829)
    finally:
        await channel.close()

    assert excinfo.value.code == RISK_PAUSED
    assert breaker.status(now=1000.0)["paused"] is True


async def test_add_thread_uses_pc_signature_and_reads_tid() -> None:
    """发主题帖走 PC 接口 ``/c/c/thread/add_pc``：先取网页 tbs，再带 sign 发 multipart。"""

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/c/s/login":
            return login_ok()
        if path == "/dc/common/tbs":
            seen["tbs_cookie"] = request.headers.get("Cookie", "")
            return httpx.Response(200, json={"tbs": "web-tbs", "is_login": 1})
        seen["path"] = path
        seen["body"] = request.content
        seen["ctype"] = request.headers.get("content-type", "")
        return httpx.Response(200, json={"error_code": "0", "data": {"tid": 888, "pid": 777}})

    channel = make_channel(handler)
    try:
        result = await channel.add_thread(bar="python", forum_id=155829, title="标题", content="正文")
    finally:
        await channel.close()

    assert result.thread_id == 888
    assert result.post_id == 777
    assert seen["path"] == "/c/c/thread/add_pc"
    assert seen["ctype"].startswith("multipart/form-data")
    body = seen["body"]
    for field in (b'name="kw"', b'name="fid"', b'name="title"', b'name="content"',
                  b'name="tbs"', b'name="sign"', b'name="subapp_type"'):
        assert field in body
    assert "web-tbs".encode() in body


async def test_pc_sign_matches_known_vector() -> None:
    """PC 签名必须是小写 MD5，且对排序后的 k=v 加盐。"""

    from tieba_cli.gateway.bduss import PC_SIGN_SALT, compute_pc_sign

    assert compute_pc_sign({"b": "2", "a": "1"}) == hashlib.md5(
        f"a=1b=2{PC_SIGN_SALT}".encode()
    ).hexdigest()
    # sign/sig 不参与签名
    assert compute_pc_sign({"a": "1", "b": "2", "sign": "x"}) == compute_pc_sign({"a": "1", "b": "2"})
    assert compute_pc_sign({"a": "1"}) == compute_pc_sign({"a": "1"}).lower()


def test_pc_sign_matches_independent_vector() -> None:
    """PC 签名的固定向量，用 Node(OpenSSL) 独立算出来，防止算法被改坏。

    期望值来源（Node 自己排序拼串，别手拼——我第一版手拼把 tbs 排错位置算错了）::

        node -e "
          const c=require('crypto');
          const f={kw:'test',fid:'1',st_type:'from_frs',tbs:'abc',
                   subapp_type:'pc',_client_type:'20'};
          const raw=Object.keys(f).sort().map(k=>k+'='+f[k]).join('');
          console.log(c.createHash('md5').update(raw+'36770b...').digest('hex'));"

    另外 2026-12-05 用真实浏览器抓包做过逐字核对（`/c/c/forum/unfavolike_pc`，
    真实 tbs 下算出 `89a47027a1da1b7f88b68d65c9d81e79`，与抓包一致）。那个向量
    没写进测试，因为 tbs 是会话令牌，不该进仓库。
    """

    from tieba_cli.gateway.bduss import compute_pc_sign

    fields = {
        "kw": "test",
        "fid": "1",
        "st_type": "from_frs",
        "tbs": "abc",
        "subapp_type": "pc",
        "_client_type": "20",
    }
    assert compute_pc_sign(fields) == "00ffed0ee85b35b0fedd616783ad93c6"


async def test_web_tbs_requires_login() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/c/s/login":
            return login_ok()
        return httpx.Response(200, json={"tbs": "abc", "is_login": 0})

    channel = make_channel(handler)
    try:
        with pytest.raises(ToolError) as excinfo:
            await channel.add_thread(bar="python", forum_id=155829, title="t", content="c")
    finally:
        await channel.close()

    assert excinfo.value.code == "LOGIN_REQUIRED"


async def test_add_thread_error_raises_with_business_code() -> None:
    """空标题/吧不存在这类业务错误要带出 2302xx 码，而不是笼统失败。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/c/s/login":
            return login_ok()
        if request.url.path == "/dc/common/tbs":
            return httpx.Response(200, json={"tbs": "web-tbs", "is_login": 1})
        return httpx.Response(200, json={"error_code": "230020", "error_msg": "标题为空"})

    channel = make_channel(handler)
    try:
        with pytest.raises(ToolError) as excinfo:
            await channel.add_thread(bar="python", forum_id=155829, title="", content="c")
    finally:
        await channel.close()

    assert excinfo.value.code == "UPSTREAM_ERROR"
    assert excinfo.value.details["no"] == 230020
    assert "标题为空" in excinfo.value.message


async def test_add_thread_url_encodes_chinese_forum_in_referer() -> None:
    """回归：Referer 里拼中文吧名会让 httpx 在写 header 时抛 UnicodeEncodeError。

    2026-12-05 真实发帖时踩到：单测全用 ASCII 吧名（python），所以没有暴露。
    """

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/c/s/login":
            return login_ok()
        if request.url.path == "/dc/common/tbs":
            return httpx.Response(200, json={"tbs": "web-tbs", "is_login": 1})
        seen["referer"] = request.headers.get("Referer", "")
        return httpx.Response(200, json={"error_code": "230274", "error_msg": "吧不存在"})

    channel = make_channel(handler)
    try:
        with pytest.raises(ToolError):
            await channel.add_thread(bar="大肥鱼", forum_id=9782576, title="标题", content="正文")
    finally:
        await channel.close()

    referer = seen["referer"]
    referer.encode("ascii")  # 必须是纯 ASCII，否则真实请求会直接崩
    assert "%E5%A4%A7%E8%82%A5%E9%B1%BC" in referer


async def test_post_with_pid_succeeds_and_uses_new_endpoint() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/c/s/login":
            return login_ok()
        seen["path"] = request.url.path
        seen["body"] = request.content.decode()
        seen["cookie"] = request.headers.get("Cookie", "")
        return httpx.Response(200, json={"no": 0, "data": {"pid": 987654}})

    channel = make_channel(handler)
    try:
        result = await channel.add_post(123, "正常内容", kw="python", fid=155829)
    finally:
        await channel.close()

    assert result.post_id == 987654
    assert seen["path"] == "/mo/q/apubpost"
    assert "z=123" in seen["body"]
    assert "fid=155829" in seen["body"]
    assert "BDUSS=fake-bduss" in seen["cookie"]


async def test_login_failure_raises_login_required() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error_code": "110001"})

    channel = make_channel(handler)
    try:
        with pytest.raises(ToolError) as excinfo:
            await channel.add_post(123, "x", kw="python", fid=1)
    finally:
        await channel.close()

    assert excinfo.value.code == "LOGIN_REQUIRED"
