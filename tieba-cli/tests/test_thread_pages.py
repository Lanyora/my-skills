"""``thread_pages``：一次连读多页，轮次从 N 降到 1。"""

from __future__ import annotations

from typing import Any

import pytest

from tieba_cli.config import Settings
from tieba_cli.gateway.aiotieba_gateway import AiotiebaGateway
from tieba_cli.models import ThreadDetail, ThreadFloor
from tieba_cli.render import render_thread


def page_detail(page: int, *, total: int = 5, floors: int = 3, text: str = "内容") -> ThreadDetail:
    return ThreadDetail(
        tid=1, title="标题", fname="某吧", page=page, total_page=total,
        has_more=page < total,
        floors=[ThreadFloor(floor=(page - 1) * 30 + i + 1, pid=page * 100 + i, text=text) for i in range(floors)],
    )


class Fake(AiotiebaGateway):
    def __init__(self, provider: Any) -> None:
        super().__init__(Settings())
        self._provider = provider
        self.calls: list[int] = []
        self.slept: list[float] = []

    async def thread(self, tid: int, page: int = 1, floors: int = 20, comments: int = 3) -> ThreadDetail:
        self.calls.append(page)
        return self._provider(page)

    async def close(self) -> None:  # pragma: no cover - 未建立客户端
        return None


async def test_pages_merge_into_one_detail() -> None:
    gw = Fake(lambda page: page_detail(page))
    merged = await gw.thread_pages(1, page=1, pages=3)

    assert gw.calls == [1, 2, 3]
    assert merged.pages_read == 3
    assert merged.page == 1
    assert len(merged.floors) == 9
    assert merged.floors[0].floor == 1 and merged.floors[-1].floor == 63


async def test_stops_when_no_more_pages() -> None:
    gw = Fake(lambda page: page_detail(page, total=2))
    merged = await gw.thread_pages(1, page=1, pages=8)

    assert gw.calls == [1, 2], "has_more=False 之后不该继续请求"
    assert merged.pages_read == 2
    assert merged.has_more is False


async def test_stops_on_char_budget() -> None:
    gw = Fake(lambda page: page_detail(page, total=99, text="字" * 500))
    merged = await gw.thread_pages(1, page=1, pages=10, budget_chars=1200)

    assert merged.pages_read < 10
    assert merged.stopped_reason and "预算" in merged.stopped_reason


async def test_single_page_is_unchanged() -> None:
    gw = Fake(lambda page: page_detail(page))
    merged = await gw.thread_pages(1, page=4, pages=1)

    assert merged.page == 4 and merged.pages_read == 1 and merged.stopped_reason is None


async def test_render_shows_page_range() -> None:
    gw = Fake(lambda page: page_detail(page))
    merged = await gw.thread_pages(1, page=1, pages=3)
    out = render_thread(merged, comments=0, fmt="md")

    assert "第 1–3 页" in out


async def test_render_reports_budget_stop() -> None:
    gw = Fake(lambda page: page_detail(page, total=99, text="字" * 500))
    merged = await gw.thread_pages(1, page=1, pages=10, budget_chars=1200)
    out = render_thread(merged, comments=0, fmt="md")

    assert "提前停下" in out
