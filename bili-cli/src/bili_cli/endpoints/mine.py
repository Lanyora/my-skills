"""我的内容端点：收藏夹、收藏内容、观看历史。全部需要登录。"""

from __future__ import annotations

from ..kernel.errors import invalid_input
from ..transport import Policy, Transport
from . import _sdk
from .models import (
    FavoriteFolder,
    FavItem,
    HistoryItem,
    normalize_favorite_folders,
    normalize_fav_items,
    normalize_history,
)


def _transport(transport: Transport | None) -> Transport:
    if transport is not None:
        return transport
    from .. import runtime

    return runtime.get().transport


def _check_page(page: int) -> int:
    if page < 1:
        raise invalid_input(f"page 从 1 开始，收到 {page}")
    return page


def _check_media_id(media_id: str) -> str:
    text = str(media_id).strip()
    if not text.isdigit() or int(text) <= 0:
        raise invalid_input(f"不是合法的收藏夹 id：{media_id}", next="传数字 media_id")
    return text


async def favorites(*, transport: Transport | None = None) -> list[FavoriteFolder]:
    """我的收藏夹列表。"""
    t = _transport(transport)
    uid = await t.call(
        Policy("mine.self", retries=1),
        lambda: _sdk.fetch_self_mid(),
    )
    raw = await t.call(
        Policy("mine.favorites", ttl=600, retries=1),
        lambda: _sdk.fetch_favorite_folders(uid),
        cache_key=f"mine.favorites:{uid}",
    )
    return normalize_favorite_folders(raw)


async def favorite_items(
    media_id: str, *, page: int = 1, transport: Transport | None = None
) -> list[FavItem]:
    """某个收藏夹里的视频。"""
    media_id = _check_media_id(media_id)
    _check_page(page)
    t = _transport(transport)
    raw = await t.call(
        Policy("mine.favorite_items", ttl=300, retries=1),
        lambda: _sdk.fetch_favorite_items(media_id, page),
        cache_key=f"mine.favorite_items:{media_id}:{page}",
    )
    return normalize_fav_items(raw)


async def history(*, page: int = 1, transport: Transport | None = None) -> list[HistoryItem]:
    """观看历史。"""
    _check_page(page)
    t = _transport(transport)
    raw = await t.call(
        Policy("mine.history", retries=1),
        lambda: _sdk.fetch_history(page),
    )
    return normalize_history(raw)
