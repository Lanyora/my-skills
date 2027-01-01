"""发主题帖、回读核对、出站脱敏与熔断。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tieba_cli.config import Settings
from tieba_cli.creds import CredentialsStore
from tieba_cli.errors import CHANNEL_UNAVAILABLE, OUTBOUND_BLOCKED, RESULT_UNKNOWN, RISK_PAUSED, ToolError
from tieba_cli.breaker import BreakerStore
from tieba_cli.models import ThreadDetail, ThreadFloor, ForumThread
from tieba_cli.services.act import ActService


def payload(text: str) -> dict[str, Any]:
    return json.loads(text.split("```json")[-1].split("```")[0])


def floor(pid: int, text: str, author_id: int = 42, author: str = "me") -> ThreadFloor:
    return ThreadFloor(pid=pid, floor=pid % 100, text=text, author_id=author_id, author=author)


class Gateway:
    """可配置的假 Gateway：帖子里有哪些楼层、吧里有哪些主题帖。"""

    def __init__(self, floors: list[ThreadFloor] | None = None, threads: list[ForumThread] | None = None):
        self.floors = floors or []
        self.threads = threads or []
        self.thread_calls = 0

    async def thread(self, tid: int, page: int = 1, floors: int = 30, comments: int = 0) -> ThreadDetail:
        self.thread_calls += 1
        return ThreadDetail(
            tid=tid, title="回读用标题", fname="python", floors=self.floors, total_page=1
        )

    async def forum_threads(self, kw: str, sort: str, page: int, limit: int) -> Any:
        class _Forum:
            fid = 155829

        class _Page:
            pass

        result = _Page()
        result.forum = _Forum()
        result.threads = self.threads
        return result


class Client:
    """假 BDUSS 通道：可配置回执与异常。"""

    def __init__(self, *, post_id: int = 0, unknown: bool = False, tid: int = 0, error: Exception | None = None):
        self.post_id = post_id
        self.unknown = unknown
        self.tid = tid
        self.error = error
        self.calls: list[tuple[Any, ...]] = []

    async def add_post(self, thread_id: int, content: str, *, kw: str = "", fid: int = 0) -> Any:
        self.calls.append(("add_post", thread_id, content))
        if self.error:
            raise self.error
        return _Result(thread_id=thread_id, post_id=self.post_id, unknown=self.unknown, uid=42)

    async def add_thread(self, *, bar: str, forum_id: int, title: str, content: str) -> Any:
        self.calls.append(("add_thread", bar, forum_id, title, content))
        if self.error:
            raise self.error
        return _Result(thread_id=self.tid, post_id=self.post_id, unknown=self.unknown, uid=42)

    async def op_agree(self, thread_id: int, *, op_type: int = 0, **kwargs: Any) -> Any:
        self.calls.append(("op_agree", thread_id, op_type))
        return _Result(thread_id=thread_id)

    async def close(self) -> None:
        pass


class _Result:
    def __init__(self, **kwargs: Any) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)
        self.thread_id = getattr(self, "thread_id", 0)
        self.post_id = getattr(self, "post_id", 0)
        self.unknown = getattr(self, "unknown", False)
        self.uid = getattr(self, "uid", 0)


def make(
    tmp_path,
    *,
    bduss: str = "",
    client: Client | None = None,
    gateway: Gateway | None = None,
    breaker: BreakerStore | None = None,
) -> tuple[ActService, Client, Gateway]:
    store = CredentialsStore(tmp_path / "credentials.json")
    if bduss:
        store.import_credentials(bduss=bduss)
    fake = client or Client()
    gw = gateway or Gateway()
    service = ActService(
        store,
        Settings(credentials_path=store.path),
        gateway=gw,
        bduss_factory=lambda _bduss, _stoken: fake,
        breaker=breaker,
        sleep=_no_sleep,
    )
    return service, fake, gw


async def _no_sleep(_seconds: float) -> None:
    return None


# ---------------------------------------------------------------- 发主题帖


async def test_post_preview_without_credentials(tmp_path) -> None:
    service, client, _ = make(tmp_path)
    data = payload(await service.post("python", "标题", "正文"))

    assert data["ok"] is True and data["preview"] is True
    assert data["forum"] == "python"
    assert data["rate_limit"]["remaining"] == 6
    assert client.calls == []


async def test_post_confirm_without_bduss_is_channel_unavailable(tmp_path) -> None:
    service, client, _ = make(tmp_path)
    with pytest.raises(ToolError) as excinfo:
        await service.post("python", "标题", "正文", confirm=True)
    assert excinfo.value.code == CHANNEL_UNAVAILABLE
    assert client.calls == []


async def test_post_preview_with_bduss_uses_bduss_channel(tmp_path) -> None:
    service, client, _ = make(tmp_path, bduss="fake-bduss")
    data = payload(await service.post("python", "标题", "正文"))
    assert data["channel"] == "bduss"
    assert client.calls == []


async def test_post_confirm_sends_thread(tmp_path) -> None:
    service, client, _ = make(tmp_path, bduss="fake-bduss", client=Client(tid=998877, post_id=1))
    data = payload(await service.post("python", "标题", "正文", confirm=True))

    assert data["ok"] is True
    assert data["tid"] == 998877
    assert data["forum"] == "python"
    assert client.calls and client.calls[0][0] == "add_thread"
    assert client.calls[0][1] == "python"


async def test_post_rejects_markdown_title(tmp_path) -> None:
    service, _, _ = make(tmp_path, bduss="fake-bduss")
    with pytest.raises(ToolError):
        await service.post("python", "# 带标题的 Markdown", "正文")


async def test_post_rejects_overlong_title(tmp_path) -> None:
    service, _, _ = make(tmp_path, bduss="fake-bduss")
    with pytest.raises(ToolError):
        await service.post("python", "标" * 61, "正文")


# ---------------------------------------------------------------- 出站脱敏


async def test_comment_with_local_path_is_blocked_before_any_request(tmp_path) -> None:
    service, client, _ = make(tmp_path, bduss="fake-bduss")
    leaky = r"看这个 C:\Users\example\.config\tieba-cli\credentials.json"
    with pytest.raises(ToolError) as excinfo:
        await service.comment("1234567", leaky, confirm=True)

    assert excinfo.value.code == OUTBOUND_BLOCKED
    assert "findings" in excinfo.value.details
    assert client.calls == []


async def test_post_with_secret_value_is_blocked(tmp_path) -> None:
    secret = "abc123def456ghi789"
    service, client, _ = make(tmp_path, bduss=secret)
    with pytest.raises(ToolError) as excinfo:
        await service.post("python", "标题", f"这串是 {secret} 别外传", confirm=True)

    assert excinfo.value.code == OUTBOUND_BLOCKED
    assert client.calls == []


# ---------------------------------------------------------------- 回读核对


async def test_comment_unknown_but_readback_finds_floor(tmp_path) -> None:
    gateway = Gateway(floors=[floor(1001, "别的内容"), floor(1002, "  我刚才发的话 ")])
    service, _, _ = make(
        tmp_path, bduss="fake-bduss", client=Client(post_id=0, unknown=True), gateway=gateway
    )
    data = payload(await service.comment("1234567", "我刚才发的话", confirm=True))

    assert data["ok"] is True
    assert data["pid"] == 1002
    assert data["verified_by"] == "readback"


async def test_comment_unknown_and_readback_miss_is_result_unknown(tmp_path) -> None:
    gateway = Gateway(floors=[floor(1001, "完全不相干")])
    service, client, _ = make(
        tmp_path, bduss="fake-bduss", client=Client(post_id=0, unknown=True), gateway=gateway
    )
    with pytest.raises(ToolError) as excinfo:
        await service.comment("1234567", "我说的话", confirm=True)

    assert excinfo.value.code == RESULT_UNKNOWN
    assert excinfo.value.retryable is False
    assert excinfo.value.details["draft"] == "我说的话"
    # 只发了一次，绝不重发
    assert len(client.calls) == 1


async def test_comment_readback_ignores_other_authors(tmp_path) -> None:
    gateway = Gateway(floors=[floor(1001, "我说的话", author_id=999)])
    service, _, _ = make(
        tmp_path, bduss="fake-bduss", client=Client(post_id=0, unknown=True), gateway=gateway
    )
    with pytest.raises(ToolError) as excinfo:
        await service.comment("1234567", "我说的话", confirm=True)
    assert excinfo.value.code == RESULT_UNKNOWN


async def test_comment_readback_ambiguous_is_unknown(tmp_path) -> None:
    gateway = Gateway(floors=[floor(1001, "我说的话"), floor(1002, "我说的话")])
    service, _, _ = make(
        tmp_path, bduss="fake-bduss", client=Client(post_id=0, unknown=True), gateway=gateway
    )
    with pytest.raises(ToolError) as excinfo:
        await service.comment("1234567", "我说的话", confirm=True)
    assert excinfo.value.code == RESULT_UNKNOWN


async def test_post_unknown_but_readback_finds_thread(tmp_path) -> None:
    threads = [
        ForumThread(tid=555, title="我的新帖", author="me", author_id=42),
        ForumThread(tid=556, title="别人的帖", author="me", author_id=42),
    ]
    service, _, _ = make(
        tmp_path,
        bduss="fake-bduss",
        client=Client(tid=0, post_id=0, unknown=True),
        gateway=Gateway(threads=threads),
    )
    data = payload(await service.post("python", "我的新帖", "正文", confirm=True))
    assert data["ok"] is True
    assert data["tid"] == 555
    assert data["verified_by"] == "readback"


# ---------------------------------------------------------------- 熔断


async def test_breaker_pauses_before_any_write(tmp_path) -> None:
    state = BreakerStore(tmp_path / "breaker.json", clock=lambda: 1000.0)
    state.trip("HTTP 403", code=403, now=1000.0)
    service, client, _ = make(tmp_path, bduss="fake-bduss", breaker=state)

    with pytest.raises(ToolError) as excinfo:
        await service.comment("1234567", "正常内容", confirm=True)

    assert excinfo.value.code == RISK_PAUSED
    assert client.calls == []


async def test_breaker_rejects_like_too(tmp_path) -> None:
    state = BreakerStore(tmp_path / "breaker.json", clock=lambda: 1000.0)
    state.trip("no=271", code=271, now=1000.0)
    service, client, _ = make(tmp_path, bduss="fake-bduss", breaker=state)

    with pytest.raises(ToolError) as excinfo:
        await service.like("1234567", "like", confirm=True)
    assert excinfo.value.code == RISK_PAUSED
    assert client.calls == []
