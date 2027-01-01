"""列式 JSON 的不变量：每行长度必须等于表头长度。

列式的全部风险都在这里——一旦某行少一个字段，整个数组就错位，而
``f[2]`` 依然"能取到一个值"，只是取错了。所以这条必须锁死。
"""

from __future__ import annotations

import json
from typing import Any

from tieba_cli.models import (
    ForumInfo,
    ForumPage,
    ForumThread,
    HotTopic,
    SearchPage,
    SearchResult,
    ThreadComment,
    ThreadDetail,
    ThreadFloor,
    UserProfile,
    UserThread,
)
from tieba_cli.render import render_brief, render_forum, render_thread
from tieba_cli.render_lists import render_hot, render_search, render_user


def payload(text: str) -> dict[str, Any]:
    return json.loads(text.split("```json")[-1].split("```")[0])


def assert_table(data: dict[str, Any], key: str) -> list[list[Any]]:
    """表头与每一行对齐，且没有残留的对象式数组。"""

    cols = data.get(f"{key}_cols")
    rows = data.get(key)
    assert isinstance(cols, list) and cols, f"{key}_cols 缺失"
    assert isinstance(rows, list), f"{key} 应该是数组"
    for index, row in enumerate(rows):
        assert isinstance(row, list), f"{key}[{index}] 还是对象，没转成列式"
        assert len(row) == len(cols), f"{key}[{index}] 长度 {len(row)} != 表头 {len(cols)}"
    return rows


def floor(no: int, pid: int, text: str = "内容", comments: list[ThreadComment] | None = None) -> ThreadFloor:
    return ThreadFloor(
        floor=no, pid=pid, author="某人", author_id=42, level=3, text=text,
        images=["http://img/1.jpg"], agree_num=1, reply_num=0, create_time=1600000000,
        is_thread_author=(no == 1), comments=comments or [],
    )


def detail() -> ThreadDetail:
    return ThreadDetail(
        tid=123, title="标题", fname="某吧", author="某人", author_id=42,
        content="主楼正文", images=["http://img/0.jpg"], url="https://tieba.baidu.com/p/123",
        total_page=2, has_more=True,
        floors=[
            floor(1, 1001),
            floor(2, 1002, comments=[ThreadComment(pid=2001, author="甲", author_id=7, text="楼中楼", floor=2)]),
        ],
    )


def test_thread_tables_aligned() -> None:
    data = payload(render_thread(detail()))
    rows = assert_table(data, "floors")
    assert len(rows) == 2
    assert rows[1][0] == 2  # floor 在第一列

    comments = assert_table(data, "comments")
    assert len(comments) == 1
    assert comments[0][0] == 2, "楼中楼必须带父楼号"
    assert comments[0][1] == 2001


def test_thread_has_no_object_arrays_left() -> None:
    data = payload(render_thread(detail()))
    assert all(isinstance(item, list) for item in data["floors"])
    assert isinstance(data["floors_cols"], list)


def test_forum_table_aligned() -> None:
    page = ForumPage(
        kw="某吧", sort="latest", page=1, total_page=3, has_more=True,
        forum=ForumInfo(fid=1, fname="某吧"),
        threads=[ForumThread(tid=1, title="a", author="x", author_id=9, url="u1"),
                 ForumThread(tid=2, title="b", author="y", author_id=8, url="u2")],
    )
    rows = assert_table(payload(render_forum(page)), "threads")
    assert [row[0] for row in rows] == [1, 2]


def test_search_and_hot_aligned() -> None:
    page = SearchPage(q="q", forum="某吧", page=1, results=[
        SearchResult(tid=1, title="a", author="x", url="u"), SearchResult(tid=2, title="b", url="v"),
    ])
    assert len(assert_table(payload(render_search(page)), "results")) == 2

    topics = [HotTopic(topic_id=1, name="n", discuss_num=5, url="u")]
    assert len(assert_table(payload(render_hot(topics)), "topics")) == 1


def test_user_does_not_duplicate_threads() -> None:
    profile = UserProfile(
        user_id=1, user_name="u", nick_name="n", threads=[UserThread(tid=1, title="t", url="u")],
    )
    data = payload(render_user(profile))
    assert "threads" not in (data.get("user") or {}), "user 里不该再塞一份 threads"
    assert len(assert_table(data, "threads")) == 1


def test_brief_hot_floors_aligned() -> None:
    data = payload(render_brief(detail()))
    assert_table(data, "hot_floors")


# ---------------------------------------------------------------- 去水 / 输出形态


def water_thread(count: int = 8, text: str = "d") -> ThreadDetail:
    floors = [floor(1, 1001, text="主楼正文")]
    floors += [floor(no, 1000 + no, text=text) for no in range(2, 2 + count)]
    return ThreadDetail(
        tid=9, title="水楼", fname="某吧", author="某人", author_id=42,
        url="https://tieba.baidu.com/p/9", floors=floors, total_page=1,
    )


def test_dedupe_collapses_short_repeats() -> None:
    data = payload(render_thread(water_thread(8)))
    assert data["deduped"] == 8, "第 2–9 楼全是 d，应折 8 条"
    assert len(data["floors"]) == 1, "折叠后只剩主楼"
    runs = assert_table(data, "runs")
    assert runs[0][:3] == [2, 9, 8]
    assert runs[0][3] == "d×8", "折叠段要带摘要，不然读者不知道折了什么"


def test_dedupe_off_keeps_everything() -> None:
    data = payload(render_thread(water_thread(8), dedupe="off"))
    assert data["deduped"] == 0
    assert len(data["floors"]) == 9


def test_dedupe_never_folds_main_floor_or_long_text() -> None:
    # 主楼天然不折：即使只有一层也是它自己
    data = payload(render_thread(water_thread(1), dedupe="off"))
    assert len(data["floors"]) == 2

    long_text = "这是一句足够长的正式发言，用来验证长文本永不折叠的规则是否生效。"
    data = payload(render_thread(water_thread(12, text=long_text)))
    assert data["deduped"] == 0, "超过 20 字的重复不折"


def test_dedupe_all_folds_shorter_runs() -> None:
    data = payload(render_thread(water_thread(3), dedupe="all"))
    assert data["deduped"] == 3


def test_format_md_has_no_json_block() -> None:
    out = render_thread(water_thread(4), fmt="md")
    assert "```json" not in out
    assert "水楼" in out


def test_format_json_has_no_markdown() -> None:
    out = render_thread(water_thread(4), fmt="json")
    assert out.strip().startswith("```json")
    assert "## 楼层" not in out


def test_format_rejects_unknown() -> None:
    import pytest as _pytest

    from tieba_cli.errors import INVALID_ARGUMENT, ToolError

    with _pytest.raises(ToolError) as excinfo:
        render_thread(water_thread(2), fmt="yaml")
    assert excinfo.value.code == INVALID_ARGUMENT


def test_floor_and_comment_columns_share_prefix() -> None:
    """两表前 7 列必须对齐（第 0 列除外），否则写死下标会静默取错值。

    真实踩过的坑：floors 的 text 在第 5 列、comments 的 text 在第 4 列，
    于是「text 取第 5 列」在 comments 上拿到的是 create_time——不报错。
    """

    from tieba_cli.render import COMMENT_COLS, FLOOR_COLS

    assert FLOOR_COLS[1:7] == COMMENT_COLS[1:7], "1..6 列必须完全一致"
    assert FLOOR_COLS[0] == "floor" and COMMENT_COLS[0] == "parent_floor"
    # 表专属字段必须在共享前缀之后
    assert FLOOR_COLS.index("level") >= 7 and COMMENT_COLS.index("reply_to") >= 7


def test_runs_use_summary_not_text() -> None:
    """折叠段存的是摘要，不能和正文共用 text 这个列名。"""

    data = payload(render_thread(water_thread(8)))
    assert data["runs_cols"][3] == "summary"
    assert "text" not in data["runs_cols"]


# ---------------------------------------------------------------- brief 排序 / 页面回报


def brief_thread() -> ThreadDetail:
    old_hot = [
        ThreadFloor(floor=n, pid=n, author="老", author_id=9, text=f"十月的旧热楼{n}", agree_num=50)
        for n in range(2, 6)
    ]
    new_cold = [
        ThreadFloor(floor=n, pid=n, author="新", author_id=8, text=f"今天的新问题{n}", agree_num=0)
        for n in range(20, 24)
    ]
    return ThreadDetail(
        tid=1, title="bug 收集贴", fname="某吧", author="楼主", author_id=1,
        url="u", floors=[ThreadFloor(floor=1, pid=1, text="主楼", author="楼主", author_id=1)] + old_hot + new_cold,
        total_page=1,
    )


def test_brief_sort_new_surfaces_latest_floors() -> None:
    """只按赞排会把时间线打平——新问题必须能出现。"""

    hot = render_brief(brief_thread(), fmt="md", sort="hot")
    new = render_brief(brief_thread(), fmt="md", sort="new")

    assert "十月的旧热楼" in hot
    assert "今天的新问题" in new, "sort=new 必须看到最新楼层"
    assert "今天的新问题" not in hot.split("## 楼层")[0] if "## 楼层" in hot else True


def test_brief_sort_both_has_both_kinds() -> None:
    out = render_brief(brief_thread(), fmt="md", sort="both")
    assert "今天的新问题" in out and "十月的旧热楼" in out


def test_brief_sort_rejects_unknown() -> None:
    import pytest as _pytest

    from tieba_cli.errors import ToolError

    with _pytest.raises(ToolError):
        render_brief(brief_thread(), fmt="md", sort="latest")


def test_thread_reports_short_page_count() -> None:
    """请求 3 页、实际只有 1 页时必须说出来，别让人自己数。"""

    d = water_thread(3)
    d.requested_pages = 3
    out = render_thread(d, fmt="md", dedupe="off")
    assert "请求 3 页只拿到 1 页" in out
