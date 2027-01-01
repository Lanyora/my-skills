"""写端点：只负责调 SDK，不碰审计。审计在 usecases/writes.py。"""

from __future__ import annotations

from ..kernel.ids import is_bvid
from ..kernel.errors import invalid_input
from ..transport import Policy, Transport
from . import _sdk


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


async def like(bvid: str, *, on: bool = True, transport: Transport | None = None) -> dict:
    """点赞 / 取消点赞。"""
    bvid = _check_bvid(bvid)
    t = _transport(transport)
    return await t.call(Policy("act.like", kind="write"), lambda: _sdk.act_like(bvid, on))


async def comment_add(
    oid: str,
    text: str,
    *,
    root: str | None = None,
    parent: str | None = None,
    transport: Transport | None = None,
) -> dict:
    """发评论；root/parent 同时给表示楼中楼回复。"""
    text = text.strip()
    if not text:
        raise invalid_input("评论内容不能为空")
    if len(text) > 1000:
        raise invalid_input(f"评论过长：{len(text)} 字（上限 1000）")
    if root and not parent:
        parent = root
    t = _transport(transport)
    return await t.call(
        Policy("act.comment", kind="write"),
        lambda: _sdk.act_comment_add(oid, text, root=root, parent=parent),
    )


async def comment_delete(oid: str, rpid: str, *, transport: Transport | None = None) -> dict:
    """删自己的评论。"""
    t = _transport(transport)
    return await t.call(
        Policy("act.comment_delete", kind="write"),
        lambda: _sdk.act_comment_delete(oid, rpid),
    )


async def dynamic_delete(dyn_id: str, *, transport: Transport | None = None) -> dict:
    """删自己的动态。dyn_id 必须是字符串。"""
    dyn_id = str(dyn_id).strip()
    if not dyn_id.isdigit():
        raise invalid_input(f"动态 id 必须是数字字符串：{dyn_id!r}")
    t = _transport(transport)
    return await t.call(
        Policy("act.dynamic_delete", kind="write"),
        lambda: _sdk.act_dynamic_delete(dyn_id),
    )


async def follow(uid: str, *, on: bool = True, transport: Transport | None = None) -> dict:
    """关注 / 取关。"""
    uid = str(uid).strip()
    if not uid.isdigit() or int(uid) <= 0:
        raise invalid_input(f"不是合法的 UID：{uid!r}", next="传数字 UID")
    t = _transport(transport)
    return await t.call(Policy("act.follow", kind="write"), lambda: _sdk.act_follow(uid, on))


async def coin(
    bvid: str, *, num: int = 1, like: bool = False, transport: Transport | None = None
) -> dict:
    """投币（1 或 2 枚，可选顺带点赞）。"""
    bvid = _check_bvid(bvid)
    if num not in (1, 2):
        raise invalid_input(f"投币数只能是 1 或 2，收到 {num}")
    t = _transport(transport)
    return await t.call(
        Policy("act.coin", kind="write"), lambda: _sdk.act_coin(bvid, num, like)
    )


async def triple(bvid: str, *, transport: Transport | None = None) -> dict:
    """一键三连（点赞+投币+收藏）。"""
    bvid = _check_bvid(bvid)
    t = _transport(transport)
    return await t.call(Policy("act.triple", kind="write"), lambda: _sdk.act_triple(bvid))
