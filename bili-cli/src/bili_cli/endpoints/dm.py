"""私信端点：会话、消息与发送。"""

from __future__ import annotations

from ..kernel.errors import invalid_input
from ..transport import Policy, Transport
from . import _sdk
from .models import DMMessage, DMSession, normalize_dm_messages, normalize_dm_sessions


def _transport(transport: Transport | None) -> Transport:
    if transport is not None:
        return transport
    from .. import runtime

    return runtime.get().transport


def _check_uid(uid: str) -> str:
    text = str(uid).strip()
    if not text.isdigit() or int(text) <= 0:
        raise invalid_input(f"不是合法的 UID：{uid}", next="传数字 UID")
    return text


async def sessions(
    *, session_type: int = 4, transport: Transport | None = None
) -> list[DMSession]:
    """私信会话列表。session_type：1 私聊 / 2 应援团 / 3 通知 / 4 全部。"""
    if session_type not in (1, 2, 3, 4):
        raise invalid_input("session_type 只能是 1/2/3/4")
    t = _transport(transport)
    raw = await t.call(
        Policy("dm.sessions", ttl=30, retries=1),
        lambda: _sdk.fetch_dm_sessions(session_type),
        cache_key=f"dm.sessions:{session_type}",
    )
    return normalize_dm_sessions(raw or {})


async def messages(
    uid: str, *, begin_seqno: int = 0, transport: Transport | None = None
) -> list[DMMessage]:
    """与某个用户的最近消息（时间升序）。"""
    uid = _check_uid(uid)
    if begin_seqno < 0:
        raise invalid_input("begin_seqno 不能为负")
    t = _transport(transport)
    raw = await t.call(
        Policy("dm.messages", ttl=30, retries=1),
        lambda: _sdk.fetch_dm_messages(uid, begin_seqno),
        cache_key=f"dm.messages:{uid}:{begin_seqno}",
    )
    return normalize_dm_messages(raw or {})


async def send(uid: str, text: str, *, transport: Transport | None = None) -> dict:
    uid = _check_uid(uid)
    text = text.strip()
    if not text:
        raise invalid_input("私信内容不能为空")
    if len(text) > 1000:
        raise invalid_input(f"私信过长：{len(text)} 字（上限 1000）")
    t = _transport(transport)
    return await t.call(
        Policy("dm.send", kind="write"),
        lambda: _sdk.act_dm_send(uid, text),
    )
