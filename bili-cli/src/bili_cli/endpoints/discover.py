"""发现端点：搜索、热门、排行。"""

from __future__ import annotations

from ..kernel.errors import invalid_input
from ..transport import Policy, Transport
from . import _sdk
from .models import HotItem, RankItem, SearchItem, normalize_hot, normalize_rank, normalize_search

SEARCH_ORDERS = ("totalrank", "click", "pubdate", "dm")


def _transport(transport: Transport | None) -> Transport:
    if transport is not None:
        return transport
    from .. import runtime

    return runtime.get().transport


async def search_video(
    keyword: str, *, page: int = 1, order: str = "totalrank", transport: Transport | None = None
) -> list[SearchItem]:
    """视频搜索。"""
    keyword = keyword.strip()
    if not keyword:
        raise invalid_input("keyword 不能为空")
    if order not in SEARCH_ORDERS:
        raise invalid_input(f"order 只能是 {'/'.join(SEARCH_ORDERS)}，收到 {order}")
    if page < 1:
        raise invalid_input("page 从 1 开始")
    t = _transport(transport)
    raw = await t.call(
        Policy("search.video", ttl=300, retries=1),
        lambda: _sdk.fetch_search_video(keyword, page, order),
        cache_key=f"search.video:{keyword}:{page}:{order}",
    )
    return normalize_search(raw)


async def hot(*, transport: Transport | None = None) -> list[HotItem]:
    """热门列表。"""
    t = _transport(transport)
    raw = await t.call(
        Policy("discover.hot", ttl=300, retries=1),
        lambda: _sdk.fetch_hot(),
        cache_key="discover.hot",
    )
    return normalize_hot(raw)


async def rank(*, day: int = 3, transport: Transport | None = None) -> list[RankItem]:
    """全站排行，day 取 3 或 7。"""
    if day not in (3, 7):
        raise invalid_input(f"day 只能是 3 或 7，收到 {day}")
    t = _transport(transport)
    raw = await t.call(
        Policy("discover.rank", ttl=1800, retries=1),
        lambda: _sdk.fetch_rank(day),
        cache_key=f"discover.rank:{day}",
    )
    return normalize_rank(raw)
