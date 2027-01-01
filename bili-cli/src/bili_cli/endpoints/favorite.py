"""收藏端点：收藏夹列表与收藏/取消收藏。"""

from __future__ import annotations

from ..kernel.errors import invalid_input
from ..kernel.ids import is_bvid
from ..transport import Policy, Transport
from . import _sdk
from .models import FavoriteFolder, normalize_favorite_folders


def _transport(transport: Transport | None) -> Transport:
    if transport is not None:
        return transport
    from .. import runtime

    return runtime.get().transport


def _check_bvid(bvid: str) -> str:
    text = bvid.strip()
    if not is_bvid(text):
        raise invalid_input(f"不是合法的 BV 号：{bvid}", next="传 BV1xxxxxxxxx 形式")
    return text


def _check_media_id(media_id: str) -> str:
    text = str(media_id).strip()
    if not text.isdigit() or int(text) <= 0:
        raise invalid_input(f"不是合法的收藏夹 id：{media_id!r}")
    return text


async def folders(
    uid: str, *, bvid: str | None = None, transport: Transport | None = None
) -> list[FavoriteFolder]:
    """收藏夹列表；带 bvid 时每个收藏夹会带 fav_state（1=已收藏）。"""
    uid = str(uid).strip()
    if not uid.isdigit():
        raise invalid_input(f"不是合法的 UID：{uid}")
    if bvid:
        bvid = _check_bvid(bvid)
    t = _transport(transport)
    raw = await t.call(
        Policy("favorite.folders", ttl=60, retries=1),
        lambda: _sdk.fetch_favorite_folders(uid, bvid),
        cache_key=f"favorite.folders:{uid}:{bvid or ''}",
    )
    return normalize_favorite_folders(raw or {})


async def my_folders(
    *, bvid: str | None = None, transport: Transport | None = None
) -> list[FavoriteFolder]:
    """当前账号的收藏夹；带 bvid 时每个收藏夹有 fav_state。"""
    t = _transport(transport)
    uid = await t.call(Policy("mine.self", retries=1), lambda: _sdk.fetch_self_mid())
    return await folders(uid, bvid=bvid, transport=transport)


async def add(bvid: str, media_id: str, *, transport: Transport | None = None) -> dict:
    bvid = _check_bvid(bvid)
    media_id = _check_media_id(media_id)
    t = _transport(transport)
    return await t.call(
        Policy("favorite.add", kind="write"),
        lambda: _sdk.act_set_favorite(bvid, add=[int(media_id)]),
    )


async def remove(bvid: str, media_id: str, *, transport: Transport | None = None) -> dict:
    bvid = _check_bvid(bvid)
    media_id = _check_media_id(media_id)
    t = _transport(transport)
    return await t.call(
        Policy("favorite.remove", kind="write"),
        lambda: _sdk.act_set_favorite(bvid, delete=[int(media_id)]),
    )


async def create_folder(
    title: str,
    *,
    intro: str = "",
    private: bool = False,
    transport: Transport | None = None,
) -> dict:
    title = title.strip()
    if not title or len(title) > 40:
        raise invalid_input("收藏夹名称需为 1–40 字")
    intro = intro.strip()
    if len(intro) > 200:
        raise invalid_input("收藏夹简介不能超过 200 字")
    t = _transport(transport)
    return await t.call(
        Policy("favorite.folder.create", kind="write"),
        lambda: _sdk.act_favorite_folder_create(title, intro, private),
    )


async def delete_folders(media_ids: list[str], *, transport: Transport | None = None) -> dict:
    ids = [_check_media_id(m) for m in media_ids]
    if not ids:
        raise invalid_input("media_ids 不能为空")
    if len(ids) > 10:
        raise invalid_input("一次最多删除 10 个收藏夹")
    t = _transport(transport)
    return await t.call(
        Policy("favorite.folder.delete", kind="write"),
        lambda: _sdk.act_favorite_folder_delete([int(m) for m in ids]),
    )


async def move(
    aid: str, from_media_id: str, to_media_id: str, *, transport: Transport | None = None
) -> dict:
    from_media_id = _check_media_id(from_media_id)
    to_media_id = _check_media_id(to_media_id)
    if from_media_id == to_media_id:
        raise invalid_input("源收藏夹与目标收藏夹相同")
    t = _transport(transport)
    return await t.call(
        Policy("favorite.move", kind="write"),
        lambda: _sdk.act_favorite_move(from_media_id, to_media_id, [int(aid)]),
    )
