"""传输兼容层：把发往 ``tiebac.baidu.com`` 的 https 请求改写为 http。

## 为什么需要

部分网络下到 ``tiebac.baidu.com`` 的 **TLS 握手会被静默丢包**：
aiotieba 的 ``get_posts`` 走 ``https://tiebac.baidu.com/c/f/pb/page``，多次重试
全部 timeout；同域名 80 端口正常。而 aiotieba 自己的 ``get_threads``
与 ``get_comments`` 本来就用 http，所以这个改写没有引入新风险，只是把
``get_posts`` / ``get_user_threads`` 这两个被库硬编码成 https 的 App 接口拉回同一条路。

## 边界

* 只改写 ``APP_BASE_HOST``（tiebac.baidu.com）；``tieba.baidu.com`` 的 Web 接口保持 https。
* 只用于匿名只读请求，不携带任何凭据。
* 幂等：进程内只安装一次。

## 另一处：连接器强制 IPv4

aiotieba 在 ``Client.__aenter__`` 里写死 ``aiohttp.TCPConnector(family=AF_INET)``。
部分网络到该 CDN 的 **IPv4 TLS 链路不稳定**（同一域名的 IPv6 通常更快），所以
在 ``start()`` 建连接池时临时换成 ``AF_UNSPEC``（系统优先 IPv6，无 IPv6 时回落
IPv4，与 aiohttp 默认行为一致）。可用 ``TIEBA_IP_FAMILY=ipv4`` 关闭。

## 回退

设置环境变量 ``TIEBA_APP_SCHEME=https``（``config.Settings.app_scheme``）即可
关闭改写、走原生 https。改写生效时返回体会带 ``degraded_from="aiotieba_https_app"``。
"""

from __future__ import annotations

import socket
from contextlib import contextmanager
from typing import Any, Iterator

import aiohttp
from aiotieba.const import APP_BASE_HOST
from aiotieba.core.http import HttpCore

#: 传输降级标记：https 不可用 → http。
DEGRADED_HTTPS_APP = "aiotieba_https_app"

#: 需要改写 scheme 的 HttpCore 打包方法（第二个位置参数都是 url）。
_URL_PACKERS = (
    "pack_proto_request",
    "pack_form_request",
    "pack_web_get_request",
    "pack_web_form_request",
)

_orig_packers: dict[str, Any] = {}
_scheme_patch_active = False


def _rewrite_app_scheme(url: Any) -> Any:
    """只把 APP_BASE_HOST 的 https 改成 http；Web 端点保持 https。"""

    if getattr(url, "scheme", "") == "https" and getattr(url, "host", "") == APP_BASE_HOST:
        return url.with_scheme("http")
    return url


def install_app_http_scheme_patch() -> None:
    """安装 https→http 改写（幂等，进程内只装一次）。"""

    global _scheme_patch_active
    if _scheme_patch_active:
        return
    for name in _URL_PACKERS:
        original = getattr(HttpCore, name, None)
        if original is None:  # 不同 aiotieba 版本可能没有某个方法
            continue
        _orig_packers[name] = original

        def wrapper(self: Any, url: Any, *args: Any, __orig: Any = original, **kwargs: Any) -> Any:
            return __orig(self, _rewrite_app_scheme(url), *args, **kwargs)

        setattr(HttpCore, name, wrapper)
    _scheme_patch_active = True


def app_scheme_patch_active() -> bool:
    return _scheme_patch_active


class _UnspecFamilyConnector(aiohttp.TCPConnector):
    """把 aiotieba 写死的 ``family=AF_INET`` 换成 ``AF_UNSPEC``。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs["family"] = socket.AF_UNSPEC
        super().__init__(*args, **kwargs)


@contextmanager
def unspec_ip_family() -> Iterator[None]:
    """临时替换 ``aiohttp.TCPConnector``，仅在建立连接池期间生效。"""

    original = aiohttp.TCPConnector
    aiohttp.TCPConnector = _UnspecFamilyConnector  # type: ignore[misc]
    try:
        yield
    finally:
        aiohttp.TCPConnector = original  # type: ignore[misc]


__all__ = [
    "DEGRADED_HTTPS_APP",
    "install_app_http_scheme_patch",
    "app_scheme_patch_active",
    "unspec_ip_family",
]
