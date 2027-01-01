"""账号端点：登录态。"""

from __future__ import annotations

from ..kernel.ids import to_id
from ..transport import Policy, Transport
from ..transport.creds import CredentialStore
from . import _sdk


def _transport(transport: Transport | None) -> Transport:
    if transport is not None:
        return transport
    from .. import runtime

    return runtime.get().transport


async def status(*, transport: Transport | None = None) -> dict:
    """是否已登录；已登录时附带 mid 与昵称。"""
    if not CredentialStore().is_logged_in():
        return {"logged_in": False}
    t = _transport(transport)
    info = await t.call(
        Policy("auth.self", ttl=60, retries=1),
        lambda: _sdk.fetch_self_info(),
        cache_key="auth.self",
    )
    return {
        "logged_in": True,
        "mid": to_id(info.get("mid")),
        "name": str(info.get("name") or ""),
    }
