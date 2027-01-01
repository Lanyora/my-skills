"""写操作服务层单测：预览 / 校验 / 限频 / 幂等 / 通道选择，全部 mock。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tieba_cli.config import Settings
from tieba_cli.creds import CredentialsStore
from tieba_cli.errors import (
    CONTENT_REJECTED,
    CRED_MISSING,
    INVALID_ARGUMENT,
    RATE_LIMITED,
    ToolError,
)
from tieba_cli.gateway.claw import ClawResult
from tieba_cli.models import ThreadDetail
from tieba_cli.services.act import ActService, find_markdown, validate_comment


def payload(text: str) -> dict[str, Any]:
    return json.loads(text.split("```json")[-1].split("```")[0])


class Clock:
    def __init__(self, value: float = 1000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


class FakeGateway:
    async def thread(self, tid: int, **kwargs: Any) -> ThreadDetail:
        return ThreadDetail(tid=tid, title="测试帖标题", fname="python")

    async def forum_threads(self, kw: str, sort: str, page: int, limit: int) -> Any:
        class _Forum:
            fid = 155829

        class _Page:
            forum = _Forum()

        return _Page()


class FakeBduss:
    def __init__(self, post_id: int = 789) -> None:
        self.post_id = post_id
        self.calls: list[tuple[Any, ...]] = []
        self.closed = False

    async def add_post(self, thread_id: int, content: str, *, kw: str = "", fid: int = 0) -> Any:
        self.calls.append(("add_post", thread_id, content, kw, fid))
        return type("R", (), {"thread_id": thread_id, "post_id": self.post_id})()

    async def op_agree(self, thread_id: int, *, op_type: int = 0, **kwargs: Any) -> Any:
        self.calls.append(("op_agree", thread_id, op_type))
        return type("R", (), {"thread_id": thread_id})()

    async def close(self) -> None:
        self.closed = True


class FakeClaw:
    def __init__(self, post_id: int = 456) -> None:
        self.post_id = post_id
        self.calls: list[tuple[Any, ...]] = []
        self.closed = False

    async def add_post(self, thread_id: int, content: str) -> ClawResult:
        self.calls.append(("add_post", thread_id, content))
        return ClawResult(thread_id=thread_id, post_id=self.post_id)

    async def op_agree(self, thread_id: int, *, obj_type: int = 3, op_type: int = 0) -> ClawResult:
        self.calls.append(("op_agree", thread_id, obj_type, op_type))
        return ClawResult(thread_id=thread_id)

    async def close(self) -> None:
        self.closed = True


def make_service(
    tmp_path,
    *,
    token: str = "",
    bduss: str = "",
    stoken: str = "",
    clock: Clock | None = None,
    claw: FakeClaw | None = None,
    bduss_client: FakeBduss | None = None,
) -> tuple[ActService, FakeClaw, Clock]:
    store = CredentialsStore(tmp_path / "credentials.json")
    if token or bduss:
        store.import_credentials(tb_token=token, bduss=bduss, stoken=stoken)
    fake = claw or FakeClaw()
    tick = clock or Clock()
    service = ActService(
        store,
        Settings(credentials_path=store.path),
        gateway=FakeGateway(),
        claw_factory=lambda _token: fake,
        bduss_factory=lambda _bduss, _stoken: (bduss_client or FakeBduss()),
        clock=tick,
    )
    return service, fake, tick


# ---------------------------------------------------------------- 预览 / 校验


async def test_comment_preview_without_credentials(tmp_path) -> None:
    service, fake, _ = make_service(tmp_path)
    text = await service.comment("1234567", "+3", confirm=False)
    data = payload(text)

    assert data["ok"] is True
    assert data["preview"] is True
    assert data["confirm"] is False
    assert data["tid"] == 1234567
    assert data["title"] == "测试帖标题"
    assert data["channel"] == "missing"
    assert data["rate_limit"]["remaining"] == 30
    assert fake.calls == []


async def test_comment_confirm_without_credentials_is_cred_missing(tmp_path) -> None:
    service, fake, _ = make_service(tmp_path)
    with pytest.raises(ToolError) as excinfo:
        await service.comment("1234567", "+3", confirm=True)

    assert excinfo.value.code == CRED_MISSING
    assert fake.calls == []


async def test_comment_rejects_too_long_content(tmp_path) -> None:
    service, fake, _ = make_service(tmp_path)
    with pytest.raises(ToolError) as excinfo:
        await service.comment("1234567", "x" * 1001, confirm=False)

    assert excinfo.value.code == CONTENT_REJECTED
    assert excinfo.value.details["max"] == 1000
    assert fake.calls == []


async def test_comment_rejects_markdown(tmp_path) -> None:
    service, _, _ = make_service(tmp_path)
    with pytest.raises(ToolError) as excinfo:
        await service.comment("1234567", "**加粗**", confirm=False)

    assert excinfo.value.code == CONTENT_REJECTED
    assert "Markdown" in excinfo.value.message


def test_validate_comment_accepts_plain_text() -> None:
    assert validate_comment("  +3  ") == "+3"
    assert validate_comment("#(滑稽) 好活") == "#(滑稽) 好活"
    assert find_markdown("+3") is None
    assert find_markdown("**x**") == "粗体 **"


# ---------------------------------------------------------------- 成功 / 幂等


async def test_comment_success_with_token(tmp_path) -> None:
    service, fake, _ = make_service(tmp_path, token="tok_abcdefgh")
    text = await service.comment("1234567", "+3", confirm=True)
    data = payload(text)

    assert data["ok"] is True
    assert data["pid"] == 456
    assert data["url"].endswith("/p/1234567?pid=456")
    assert data["channel"] == "claw"
    assert data["idempotent"] is False
    assert fake.calls == [("add_post", 1234567, "+3")]
    assert fake.closed is True


async def test_comment_idempotent_within_window(tmp_path) -> None:
    clock = Clock()
    service, fake, _ = make_service(tmp_path, token="tok_abcdefgh", clock=clock)
    first = payload(await service.comment("1234567", "+3", confirm=True))
    second = payload(await service.comment("1234567", "+3", confirm=True))

    assert first["idempotent"] is False
    assert second["idempotent"] is True
    assert second["pid"] == first["pid"]
    assert len(fake.calls) == 1

    clock.value += 61  # 超出 60s 窗口后不再幂等
    third = payload(await service.comment("1234567", "+3", confirm=True))
    assert third["idempotent"] is False
    assert len(fake.calls) == 2


async def test_comment_local_rate_limit_interval(tmp_path) -> None:
    service, fake, _ = make_service(tmp_path, token="tok_abcdefgh")
    await service.comment("1234567", "第一条", confirm=True)

    with pytest.raises(ToolError) as excinfo:
        await service.comment("1234567", "第二条", confirm=True)

    assert excinfo.value.code == RATE_LIMITED
    assert excinfo.value.details["scope"] == "interval"
    assert excinfo.value.details["retry_after"] == 10
    assert len(fake.calls) == 1


async def test_comment_hourly_cap(tmp_path) -> None:
    clock = Clock()
    service, fake, _ = make_service(tmp_path, token="tok_abcdefgh", clock=clock)
    # 直接灌满 30 条历史记录，模拟一小时内已发满
    service._comment_state.hits.extend([clock.value] * 30)  # noqa: SLF001

    with pytest.raises(ToolError) as excinfo:
        await service.comment("1234567", "第 31 条", confirm=True)

    assert excinfo.value.code == RATE_LIMITED
    assert excinfo.value.details["scope"] == "hour"
    assert fake.calls == []


# ---------------------------------------------------------------- 点赞


async def test_like_preview_without_credentials(tmp_path) -> None:
    service, fake, _ = make_service(tmp_path)
    text = await service.like("1234567", "like", confirm=False)
    data = payload(text)

    assert data["ok"] is True
    assert data["preview"] is True
    assert data["op"] == "like"
    assert data["channel"] == "missing"
    assert fake.calls == []


async def test_like_success_and_unlike(tmp_path) -> None:
    service, fake, _ = make_service(tmp_path, token="tok_abcdefgh")
    liked = payload(await service.like("1234567", "like", confirm=True))
    assert liked["status"] == "liked"
    assert ("op_agree", 1234567, 3, 0) in fake.calls

    service._like_state.last_at = None  # noqa: SLF001 - 跳过 2s 间隔，单独验证 op_type
    unliked = payload(await service.like("1234567", "unlike", confirm=True))
    assert unliked["status"] == "unliked"
    assert ("op_agree", 1234567, 3, 1) in fake.calls


async def test_like_rejects_invalid_op(tmp_path) -> None:
    service, _, _ = make_service(tmp_path)
    with pytest.raises(ToolError) as excinfo:
        await service.like("1234567", "triple", confirm=False)
    assert excinfo.value.code == INVALID_ARGUMENT


async def test_bduss_only_uses_web_channel(tmp_path) -> None:
    bduss_client = FakeBduss(post_id=789)
    service, fake, _ = make_service(tmp_path, bduss="bduss_value", bduss_client=bduss_client)

    text = await service.comment("1234567", "+3", confirm=True)
    data = payload(text)

    assert data["ok"] is True
    assert data["channel"] == "bduss"
    assert data["pid"] == 789
    assert fake.calls == []
    assert bduss_client.calls == [("add_post", 1234567, "+3", "python", 155829)]
    assert bduss_client.closed is True


async def test_invalid_target(tmp_path) -> None:
    service, _, _ = make_service(tmp_path)
    with pytest.raises(ToolError) as excinfo:
        await service.comment("not-a-tid", "+3", confirm=False)
    assert excinfo.value.code == "INVALID_TARGET"
