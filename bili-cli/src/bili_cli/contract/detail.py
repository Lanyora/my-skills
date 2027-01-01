"""detail 三档与各档的默认上限。"""

from __future__ import annotations

from enum import Enum

from ..kernel.errors import invalid_input


class Detail(str, Enum):
    BRIEF = "brief"
    STANDARD = "standard"
    FULL = "full"


DEFAULT = Detail.BRIEF


def parse_detail(value: object) -> Detail:
    if value is None or value == "":
        return DEFAULT
    if isinstance(value, Detail):
        return value
    text = str(value).strip().lower()
    for item in Detail:
        if item.value == text:
            return item
    raise invalid_input(f"detail 只能是 brief/standard/full，收到 {value!r}")


# 各档位的文本/条数上限（L4 自己的裁决策略，L2 不参与）
CAPS = {
    "desc_brief": 300,
    "desc_standard": 1000,
    "comment_brief": 120,
    "comment_standard": 400,
    "subtitle_brief": 1200,
    "subtitle_standard": 8000,
    "text_total": 20000,
    # M7：故事板 / 章节 / 楼中楼。楼中楼正文上限直接复用 comment_brief /
    # comment_standard，不另立数字（同一语义只留一处，见 m7-review P2-2）。
    "thread_brief_items": 6,
    "thread_standard_items": 20,
    "thread_full_items": 100,
    "root_text_brief": 200,
    "root_text_standard": 400,
    "chapter_brief": 10,
    "chapter_standard": 30,
    "parts_standard": 10,
    "parts_full": 50,
}
