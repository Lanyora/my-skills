"""收藏 / 取消收藏、关注 / 取关。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tieba_cli.config import Settings
from tieba_cli.creds import CredentialsStore
from tieba_cli.errors import CHANNEL_UNAVAILABLE, INVALID_ARGUMENT, ToolError
from tieba_cli.models import ThreadDetail, ThreadFloor
from tieba_cli.services.act import ActService


def payload(text: str) -> dict[str, Any]:
    return json.loads(text.split("```json")[-1].split("```")[0])


class Gateway:
    def __init__(self) -> None:
        self.title = "用来测收藏的帖子"

    async def thread(self, tid: int, page: int = 1, floors: int = 30, comments: int = 0) -> ThreadDetail:
        return ThreadDetail(
            tid=tid, title=self.title, fname="大肥鱼", author_id=1, total_page=1,
            floors=[ThreadFloor(pid=154213975307, floor=1, text="主楼", author_id=1, author="x")],
        )

    async def forum_threads(self, kw: str, sort: str, page: int, limit: int) -> Any:
        class _Forum:
            fid = 3665621 if kw == "mementomori" else 9782576

        class _Page:
            pass

        row = _Page()
        row.forum = _Forum()
        row.threads = []
        return row


class Client:
    def __init__(self, *, followed: list[str] | None = None, after: list[str] | None = None) -> None:
        self.followed = followed or []
        self.after = after
        self.calls: list[tuple[Any, ...]] = []

    async def store_post(self, thread_id: int, post_id: int, *, status: int = 1) -> dict[str, Any]:
        self.calls.append(("store_post", thread_id, post_id, status))
        return {"error_code": "0"}

    async def unstore_post(self, thread_id: int, *, fid: int, uid: int) -> dict[str, Any]:
        self.calls.append(("unstore_post", thread_id, fid, uid))
        return {"error_code": "0"}

    async def identity(self) -> int:
        return 3892568272

    async def follow_forum(self, kw: str, *, forum_id: int, follow: bool = True) -> dict[str, Any]:
        self.calls.append(("follow_forum", kw, forum_id, follow))
        if self.after is not None:
            self.followed = list(self.after)
        return {"error_code": "0"}

    async def followed_forums(self, *, page_size: int = 200) -> list[str]:
        return list(self.followed)

    async def close(self) -> None:
        pass


def make(tmp_path, *, bduss: str = "fake-bduss", client: Client | None = None):
    store = CredentialsStore(tmp_path / "credentials.json")
    if bduss:
        store.import_credentials(bduss=bduss)
    fake = client or Client()
    service = ActService(
        store,
        Settings(credentials_path=store.path),
        gateway=Gateway(),
        bduss_factory=lambda _b, _s: fake,
    )
    return service, fake


async def test_favorite_preview(tmp_path) -> None:
    service, client = make(tmp_path)
    data = payload(await service.favorite("11257527072"))
    assert data["ok"] is True and data["preview"] is True
    assert data["pid"] == 154213975307
    assert client.calls == []


async def test_favorite_collect_sends_status_1(tmp_path) -> None:
    service, client = make(tmp_path)
    data = payload(await service.favorite("11257527072", op="collect", confirm=True))
    assert data["ok"] is True
    assert ("store_post", 11257527072, 154213975307, 1) in client.calls


async def test_favorite_uncollect_uses_rmstore(tmp_path) -> None:
    """取消收藏不是 status=0，而是独立接口 rmstore_pc（fid/tid/uid）。"""
    service, client = make(tmp_path)
    await service.favorite("11257527072", op="uncollect", confirm=True)
    assert ("unstore_post", 11257527072, 9782576, 3892568272) in client.calls
    assert not any(call[0] == "store_post" for call in client.calls)


async def test_favorite_rejects_bad_op(tmp_path) -> None:
    service, _ = make(tmp_path)
    with pytest.raises(ToolError) as excinfo:
        await service.favorite("11257527072", op="save", confirm=True)
    assert excinfo.value.code == INVALID_ARGUMENT


async def test_favorite_without_credentials(tmp_path) -> None:
    service, client = make(tmp_path, bduss="")
    with pytest.raises(ToolError) as excinfo:
        await service.favorite("11257527072", confirm=True)
    assert excinfo.value.code == CHANNEL_UNAVAILABLE
    assert client.calls == []


async def test_follow_preview(tmp_path) -> None:
    service, client = make(tmp_path)
    data = payload(await service.follow("mementomori"))
    assert data["ok"] is True and data["preview"] is True
    assert client.calls == []


async def test_follow_verified_from_list(tmp_path) -> None:
    service, client = make(tmp_path, client=Client(followed=[], after=["mementomori", "大肥鱼"]))
    data = payload(await service.follow("mementomori", op="follow", confirm=True))
    assert data["ok"] is True
    assert data["verified"] is True
    assert data["total"] == 2
    assert ("follow_forum", "mementomori", 3665621, True) in client.calls


async def test_unfollow_verified_from_list(tmp_path) -> None:
    service, client = make(
        tmp_path, client=Client(followed=["mementomori"], after=["大肥鱼"])
    )
    data = payload(await service.follow("mementomori", op="unfollow", confirm=True))
    assert data["verified"] is True
    assert ("follow_forum", "mementomori", 3665621, False) in client.calls


async def test_follow_reports_unverified_when_list_disagrees(tmp_path) -> None:
    """接口说成功但列表里没变，不能报成功。"""
    service, client = make(tmp_path, client=Client(followed=[], after=[]))
    data = payload(await service.follow("mementomori", op="follow", confirm=True))
    assert data["ok"] is True
    assert data["verified"] is False


async def test_follow_rejects_bad_op(tmp_path) -> None:
    service, _ = make(tmp_path)
    with pytest.raises(ToolError) as excinfo:
        await service.follow("大肥鱼", op="subscribe", confirm=True)
    assert excinfo.value.code == INVALID_ARGUMENT
