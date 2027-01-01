"""热榜通道：httpx 直连 ``/hottopic/browse/topicList``（匿名 JSON，无需签名）。

部分网络下 ``tieba.baidu.com`` 的 IPv4 TLS 链路不稳定，但 httpx 默认
``AF_UNSPEC`` 会走 IPv6；若 https 失败则自动回退 http（同域 80 端口通常可用）。
"""

from __future__ import annotations

import html
from typing import Any

import httpx

from ..errors import HOT_UNAVAILABLE, ToolError
from ..models import HotTopic

HOT_PATH = "/hottopic/browse/topicList"
#: 先 http（IPv4 TLS 链路可能很慢），失败再回退 https。
HOT_URLS = (f"http://tieba.baidu.com{HOT_PATH}", f"https://tieba.baidu.com{HOT_PATH}")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://tieba.baidu.com/",
    "Accept": "application/json, text/plain, */*",
}


async def _fetch_payload(timeout: float) -> dict[str, Any]:
    last_error = ""
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        for url in HOT_URLS:
            try:
                response = await client.get(url, headers=HEADERS)
                response.raise_for_status()
                payload = response.json()
            except Exception as err:  # noqa: BLE001 - 逐个通道尝试
                last_error = f"{type(err).__name__}: {err}"
                continue
            if not isinstance(payload, dict):
                last_error = "热榜返回非 JSON 对象"
                continue
            if payload.get("errno") not in (0, None):
                last_error = f"errno={payload.get('errno')} errmsg={payload.get('errmsg')}"
                continue
            return payload
    raise ToolError(
        HOT_UNAVAILABLE,
        f"热榜接口不可用（https/http 均失败）：{last_error or '未知错误'}",
        retryable=True,
    )


def parse_topics(payload: dict[str, Any], limit: int) -> list[HotTopic]:
    """解析 ``data.bang_topic.topic_list``。"""

    data = payload.get("data") or {}
    bang = data.get("bang_topic") or {}
    raw_topics = bang.get("topic_list") or []
    topics: list[HotTopic] = []
    for item in raw_topics[:limit]:
        url = html.unescape(str(item.get("topic_url") or ""))
        topics.append(
            HotTopic(
                topic_id=int(item.get("topic_id") or 0),
                name=str(item.get("topic_name") or ""),
                discuss_num=int(item.get("discuss_num") or 0),
                url=url,
                desc=str(item.get("topic_desc") or item.get("abstract") or ""),
                rank=int(item.get("idx_num") or len(topics) + 1),
                pic=str(item.get("topic_pic") or ""),
            )
        )
    return topics


async def fetch_hot_topics(limit: int, timeout: float = 8.0) -> list[HotTopic]:
    """取全站热议榜（最多 30 条，接口本身固定 30 条）。"""

    payload = await _fetch_payload(timeout)
    topics = parse_topics(payload, limit)
    if not topics:
        raise ToolError(HOT_UNAVAILABLE, "热榜接口返回空列表", retryable=True)
    return topics


__all__ = ["fetch_hot_topics", "parse_topics"]
