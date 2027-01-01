"""删帖：归属校验、预览、回读确认。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tieba_cli.config import Settings
from tieba_cli.creds import CredentialsStore
from tieba_cli.errors import (
    CHANNEL_UNAVAILABLE,
    INVALID_ARGUMENT,
    NOT_AUTHOR,
    THREAD_UNAVAILABLE,
    ToolError,
)
from tieba_cli.models import ThreadDetail, ThreadFloor, ThreadComment  # noqa: F401
from tieba_cli.services.act import ActService

ME = 3892568272
OTHER = 1234567


def payload(text: str) -> dict[str, Any]:
    return json.loads(text.split("```json")[-1].split("```")[0])


def floor_obj(pid: int, author_id: int) -> ThreadFloor:
    return ThreadFloor(pid=pid, floor=2, text="正文", author_id=author_id, author="x")


class Gateway:
    def __init__(self, *, author_id: int = ME, floors: list[ThreadFloor] | None = None):
        self.author_id = author_id
        self.floors = floors or []
        self.deleted = False

    async def thread(self, tid: int, page: int = 1, floors: int = 30, comments: int = 0) -> ThreadDetail:
        if self.deleted:
            raise ToolError(THREAD_UNAVAILABLE, "帖子不存在", retryable=False)
        return ThreadDetail(
            tid=tid, title="测试主题帖", fname="大肥鱼", author_id=self.author_id,
            floors=self.floors, total_page=1, content="主楼正文",
        )

    async def forum_threads(self, kw: str, sort: str, page: int, limit: int) -> Any:
        class _Forum:
            fid = 9782576

        class _Page:
            pass

        row = _Page()
        row.forum = _Forum()
        row.threads = []
        return row


class Client:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def identity(self) -> int:
        self.calls.append(("identity",))
        return ME

    async def delete_thread(self, thread_id: int, *, fid: int) -> Any:
        self.calls.append(("delete_thread", thread_id, fid))
        return type("R", (), {"thread_id": thread_id})()

    async def delete_post(self, thread_id: int, *, fid: int, pid: int) -> Any:
        self.calls.append(("delete_post", thread_id, fid, pid))
        return type("R", (), {"thread_id": thread_id})()

    async def close(self) -> None:
        pass


async def no_sleep(_seconds: float) -> None:
    return None


def make(tmp_path, *, gateway: Gateway | None = None, bduss: str = "fake-bduss"):
    store = CredentialsStore(tmp_path / "credentials.json")
    if bduss:
        store.import_credentials(bduss=bduss)
    gw = gateway or Gateway()
    client = Client()
    service = ActService(
        store,
        Settings(credentials_path=store.path),
        gateway=gw,
        bduss_factory=lambda _b, _s: client,
        sleep=no_sleep,
    )
    return service, client, gw


async def test_delete_preview_does_not_send(tmp_path) -> None:
    service, client, _ = make(tmp_path)
    data = payload(await service.delete("11257572001", kind="thread"))
    assert data["ok"] is True and data["preview"] is True
    assert data["kind"] == "thread"
    assert client.calls == []


async def test_delete_thread_of_someone_else_is_refused(tmp_path) -> None:
    service, client, _ = make(tmp_path, gateway=Gateway(author_id=OTHER))
    with pytest.raises(ToolError) as excinfo:
        await service.delete("11257572001", kind="thread", confirm=True)

    assert excinfo.value.code == NOT_AUTHOR
    # 只发了一次登录（确认自己是谁），没有任何删除请求
    assert [call for call in client.calls if call[0] != "identity"] == []


async def test_delete_own_thread_sends_and_verifies(tmp_path) -> None:
    gateway = Gateway(author_id=ME)
    service, client, _ = make(tmp_path, gateway=gateway)

    async def delete_thread(thread_id: int, *, fid: int) -> Any:
        client.calls.append(("delete_thread", thread_id, fid))
        gateway.deleted = True
        return type("R", (), {"thread_id": thread_id})()

    client.delete_thread = delete_thread  # type: ignore[assignment]

    data = payload(await service.delete("11257572001", kind="thread", confirm=True))
    assert data["ok"] is True
    assert data["verified"] is True
    assert ("delete_thread", 11257572001, 9782576) in client.calls


async def test_delete_own_floor(tmp_path) -> None:
    gateway = Gateway(author_id=OTHER, floors=[floor_obj(154214037417, ME)])
    service, client, _ = make(tmp_path, gateway=gateway)

    data = payload(await service.delete("11257572001", kind="post", pid=154214037417, confirm=True))
    assert data["ok"] is True
    assert ("delete_post", 11257572001, 9782576, 154214037417) in client.calls


async def test_delete_post_kind_requires_pid(tmp_path) -> None:
    service, _, _ = make(tmp_path)
    with pytest.raises(ToolError) as excinfo:
        await service.delete("11257572001", kind="post", confirm=True)
    assert excinfo.value.code == INVALID_ARGUMENT


async def test_delete_rejects_unknown_kind(tmp_path) -> None:
    service, _, _ = make(tmp_path)
    with pytest.raises(ToolError) as excinfo:
        await service.delete("11257572001", kind="everything", confirm=True)
    assert excinfo.value.code == INVALID_ARGUMENT


async def test_delete_without_credentials_is_channel_unavailable(tmp_path) -> None:
    service, client, _ = make(tmp_path, bduss="")
    with pytest.raises(ToolError) as excinfo:
        await service.delete("11257572001", kind="thread", confirm=True)
    assert excinfo.value.code == CHANNEL_UNAVAILABLE
    assert client.calls == []


async def test_delete_reports_unverified_when_thread_still_readable(tmp_path) -> None:
    """回执说删了但还能读到 —— 不能谎报成功。"""
    gateway = Gateway(author_id=ME)
    service, client, _ = make(tmp_path, gateway=gateway)
    data = payload(await service.delete("11257572001", kind="thread", confirm=True))
    assert data["ok"] is True
    assert data["verified"] is False
