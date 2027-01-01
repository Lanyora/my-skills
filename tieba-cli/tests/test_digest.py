"""``digest``：一次调用速览一个吧（抽样，不承诺读完）。"""

from __future__ import annotations

import json
from typing import Any

from tieba_cli.models import ForumInfo, ForumPage, ForumThread, ThreadDetail, ThreadFloor
from tieba_cli.services.digest import build_digest, render_digest


def payload(text: str) -> dict[str, Any]:
    return json.loads(text.split("```json")[-1].split("```")[0])


def detail(tid: int, *, pages: list[int], total: int, floors: int = 6, op: str = "主楼正文") -> ThreadDetail:
    rows = [ThreadFloor(floor=1, pid=tid, text=op, author="楼主", author_id=1)]
    rows += [
        ThreadFloor(floor=n, pid=tid * 100 + n, text=f"第{n}楼有实质内容的一句话", author="客", author_id=2, agree_num=n)
        for n in range(2, 2 + floors)
    ]
    return ThreadDetail(
        tid=tid, title=f"帖子{tid}", fname="某吧", author="楼主", author_id=1,
        reply_num=100, view_num=200, agree_num=5, url=f"https://tieba.baidu.com/p/{tid}",
        content=op, floors=rows, total_page=total, sampled_pages=pages, pages_read=len(pages),
    )


class Gateway:
    def __init__(self, threads: list[ForumThread], details: dict[int, ThreadDetail]) -> None:
        self.threads = threads
        self.details = details
        self.sampled: list[int] = []

    async def forum_threads(self, kw: str, sort: str, page: int, limit: int) -> ForumPage:
        return ForumPage(
            kw=kw, sort=sort, page=1, forum=ForumInfo(fid=1, fname=kw, thread_num=len(self.threads), member_num=9),
            threads=self.threads[:limit],
        )

    async def thread_sampled(self, tid: int, *, samples: int = 3, comments: int = 0) -> ThreadDetail:
        self.sampled.append(tid)
        return self.details[tid]


async def test_digest_covers_every_thread_in_one_call() -> None:
    threads = [ForumThread(tid=1, title="一"), ForumThread(tid=2, title="二")]
    gw = Gateway(threads, {1: detail(1, pages=[1], total=1), 2: detail(2, pages=[1, 6], total=6)})

    md, data = await build_digest(gw, "某吧", threads=10, samples=3, delay=0)

    assert gw.sampled == [1, 2], "一个吧只应产生一轮抽样调用"
    assert "### 1." in md and "### 2." in md
    assert data["threads_count"] == 2


async def test_digest_states_coverage_honestly() -> None:
    threads = [ForumThread(tid=1, title="短帖"), ForumThread(tid=2, title="长帖")]
    gw = Gateway(threads, {1: detail(1, pages=[1], total=1), 2: detail(2, pages=[1, 18, 36], total=36)})

    md, _ = await build_digest(gw, "某吧", threads=10, samples=3, delay=0)

    assert "全部 1 页（已读完）" in md, "单页帖必须说读完了"
    assert "第 1、18、36 页 / 共 36 页（抽样）" in md, "抽样帖必须说抽样"
    assert md.count("（已读完）") == 1


async def test_digest_respects_char_budget() -> None:
    threads = [ForumThread(tid=i, title=f"帖{i}") for i in range(1, 11)]
    details = {i: detail(i, pages=[1], total=1, floors=8) for i in range(1, 11)}
    gw = Gateway(threads, details)

    md, data = await build_digest(gw, "某吧", threads=10, samples=1, max_chars=1200, delay=0)

    assert len(md) <= 1600, f"超预算太多：{len(md)}"
    assert data["truncated"] is True
    assert "未展开" in md, "截断必须显式说明，不能静默丢"


async def test_digest_payload_is_columnar() -> None:
    threads = [ForumThread(tid=7, title="七")]
    gw = Gateway(threads, {7: detail(7, pages=[1], total=1)})

    _, data = await build_digest(gw, "某吧", threads=5, samples=1, delay=0)

    cols = data["threads_cols"]
    for row in data["threads"]:
        assert len(row) == len(cols), "行长必须等于表头"
    assert data["threads"][0][cols.index("tid")] == 7


async def test_digest_marks_sampled_reading() -> None:
    threads = [ForumThread(tid=3, title="三")]
    gw = Gateway(threads, {3: detail(3, pages=[1, 18, 36], total=36)})

    md, _ = await build_digest(gw, "某吧", threads=5, samples=3, delay=0)

    assert "抽样" in md
    assert "不是全文" in md or "未读完" in md or "抽样" in md


async def test_render_digest_formats() -> None:
    threads = [ForumThread(tid=1, title="一")]
    gw = Gateway(threads, {1: detail(1, pages=[1], total=1)})
    md, data = await build_digest(gw, "某吧", threads=5, samples=1, delay=0)

    both = render_digest(md, data)
    assert "```json" in both
    assert "```json" not in render_digest(md, data, fmt="md")
