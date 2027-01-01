"""用户端点。"""

from __future__ import annotations

from typing import Any

from ..kernel.errors import BiliError, invalid_input
from ..transport import Policy, Transport
from . import _sdk
from .models import (
    UserProfile,
    UserVideoPage,
    normalize_user_profile,
    normalize_user_videos,
    strict_int,
)


def _transport(transport: Transport | None) -> Transport:
    if transport is not None:
        return transport
    from .. import runtime

    return runtime.get().transport


def _check_uid(uid: str) -> str:
    uid = uid.strip()
    if not uid.isdigit() or int(uid) <= 0:
        raise invalid_input(f"不是合法的 UID：{uid}", next="传数字 UID")
    return uid


def _strict_int(value: Any, field: str) -> int:
    try:
        return strict_int(value, field)
    except ValueError as exc:
        raise BiliError(
            "upstream_error", f"回读接口的 {exc}", next="可能是 SDK 或接口变更；本次写操作需要人工核对"
        ) from exc


async def profile(uid: str, *, transport: Transport | None = None) -> UserProfile:
    """UP 主资料（含粉丝/关注数）。"""
    uid = _check_uid(uid)
    t = _transport(transport)
    info_raw = await t.call(
        Policy("user.profile", ttl=86400, retries=1),
        lambda: _sdk.fetch_user_info(uid),
        cache_key=f"user.profile:{uid}",
    )
    relation = await t.call(
        Policy("user.relation", ttl=3600, retries=1),
        lambda: _sdk.fetch_relation(uid),
        cache_key=f"user.relation:{uid}",
    )
    return normalize_user_profile(info_raw, relation)


async def videos(
    uid: str, *, page: int = 1, order: str = "pubdate", transport: Transport | None = None
) -> UserVideoPage:
    """投稿列表，按发布或播放排序。"""
    uid = _check_uid(uid)
    if order not in ("pubdate", "click"):
        raise invalid_input(f"order 只能是 pubdate/click，收到 {order}")
    if page < 1:
        raise invalid_input("page 从 1 开始")
    t = _transport(transport)
    raw = await t.call(
        Policy("user.videos", ttl=600, retries=1),
        lambda: _sdk.fetch_user_videos(uid, page, order),
        cache_key=f"user.videos:{uid}:{page}:{order}",
    )
    return normalize_user_videos(raw, page=page)


async def relation(uid: str, *, transport: Transport | None = None) -> int:
    """当前账号与目标用户的关系位（写后回读用，不缓存）。

    返回 attribute 整数：0 = 从未关注；位 2 置位（``attribute & 2``）表示已关注，
    6 = 已关注 + 特别关注。SDK 调用走 _sdk.fetch_relation_attribute（与关系统计接口不同）。
    """
    uid = _check_uid(uid)
    t = _transport(transport)
    raw = await t.call(
        Policy("user.relation_attribute", retries=1),
        lambda: _sdk.fetch_relation_attribute(uid),
    )
    block = raw.get("relation") if isinstance(raw, dict) else None
    if not isinstance(block, dict) or "attribute" not in block:
        # 读不到 attribute 就不能默认 0：unfollow 会把「读不到」误判成「已取关」
        raise BiliError(
            "upstream_error",
            "关系接口返回结构异常，读不到 relation.attribute",
            next="可能是 SDK 或接口变更；本次写操作需要人工核对",
        )
    return _strict_int(block["attribute"], "relation.attribute")
