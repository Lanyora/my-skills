"""内部数据模型（与 Gateway 实现、渲染层解耦）。

全部是 `dataclass`，字段 `snake_case`，可直接 ``dataclasses.asdict``。
"""

from __future__ import annotations

import dataclasses as dcs
from typing import Any


def as_dict(obj: Any) -> Any:
    """把 dataclass 转成可 JSON 序列化的 dict（枚举转字符串）。"""

    if dcs.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: as_dict(getattr(obj, f.name)) for f in dcs.fields(obj)}
    if isinstance(obj, (list, tuple)):
        return [as_dict(item) for item in obj]
    if isinstance(obj, dict):
        return {str(k): as_dict(v) for k, v in obj.items()}
    if hasattr(obj, "name") and hasattr(obj, "value") and not isinstance(obj, (str, bytes)):
        # Enum
        return str(getattr(obj, "value", obj))
    return obj


@dcs.dataclass(slots=True)
class ForumInfo:
    """吧资料。"""

    fid: int = 0
    fname: str = ""
    member_num: int = 0
    post_num: int = 0
    thread_num: int = 0
    slogan: str = ""
    category: str = ""
    subcategory: str = ""
    avatar: str = ""

    @property
    def url(self) -> str:
        from .target import forum_url

        return forum_url(self.fname)


@dcs.dataclass(slots=True)
class ForumThread:
    """吧列表中的一条主题帖。"""

    tid: int = 0
    title: str = ""
    author: str = ""
    author_id: int = 0
    reply_num: int = 0
    view_num: int = 0
    agree_num: int = 0
    create_time: int = 0
    last_time: int = 0
    is_top: bool = False
    is_good: bool = False
    fname: str = ""
    url: str = ""
    text: str = ""


@dcs.dataclass(slots=True)
class ForumPage:
    """``forum`` 命令的返回体。"""

    forum: ForumInfo | None = None
    threads: list[ForumThread] = dcs.field(default_factory=list)
    kw: str = ""
    sort: str = "latest"
    page: int = 1
    has_more: bool = False
    total_page: int = 0
    channel: str = "aiotieba"
    degraded_from: str | None = None


@dcs.dataclass(slots=True)
class ThreadComment:
    """楼中楼的一条评论。"""

    pid: int = 0
    author: str = ""
    author_id: int = 0
    text: str = ""
    create_time: int = 0
    reply_to: int = 0
    floor: int = 0
    images: list[str] = dcs.field(default_factory=list)


@dcs.dataclass(slots=True)
class ThreadFloor:
    """帖子的一个楼层。"""

    floor: int = 0
    pid: int = 0
    author: str = ""
    author_id: int = 0
    level: int = 0
    text: str = ""
    images: list[str] = dcs.field(default_factory=list)
    agree_num: int = 0
    reply_num: int = 0
    create_time: int = 0
    is_thread_author: bool = False
    comments: list[ThreadComment] = dcs.field(default_factory=list)


@dcs.dataclass(slots=True)
class ThreadDetail:
    """``thread`` 命令的返回体。"""

    tid: int = 0
    title: str = ""
    fname: str = ""
    author: str = ""
    author_id: int = 0
    create_time: int = 0
    reply_num: int = 0
    view_num: int = 0
    agree_num: int = 0
    url: str = ""
    content: str = ""
    images: list[str] = dcs.field(default_factory=list)
    floors: list[ThreadFloor] = dcs.field(default_factory=list)
    page: int = 1
    #: 这一次实际连续读了几页（``pages=1`` 时恒为 1）。
    pages_read: int = 1
    #: 因为字符预算提前停下时的原因；``None`` 表示正常读满。
    stopped_reason: str | None = None
    #: 抽样读时实际读了哪几页（``digest`` 用），空表示连续读。
    sampled_pages: list[int] = dcs.field(default_factory=list)
    #: 调用方请求读几页；与 ``pages_read`` 不等时说明页码不够或提前停了。
    requested_pages: int = 1
    total_page: int = 0
    has_more: bool = False
    channel: str = "aiotieba"
    degraded_from: str | None = None

    @property
    def main_floor(self) -> ThreadFloor | None:
        for floor in self.floors:
            if floor.floor == 1:
                return floor
        return None


@dcs.dataclass(slots=True)
class SearchResult:
    """搜索结果的一条。"""

    tid: int = 0
    title: str = ""
    author: str = ""
    reply_num: int | None = None
    fname: str = ""
    url: str = ""
    text: str = ""
    create_time: int = 0
    kind: str = "thread"


@dcs.dataclass(slots=True)
class SearchPage:
    """``search`` 命令的返回体。"""

    q: str = ""
    forum: str | None = None
    results: list[SearchResult] = dcs.field(default_factory=list)
    page: int = 1
    has_more: bool = False
    channel: str = "aiotieba"
    degraded_from: str | None = None


@dcs.dataclass(slots=True)
class HotTopic:
    """全站热议话题。"""

    topic_id: int = 0
    name: str = ""
    discuss_num: int = 0
    url: str = ""
    desc: str = ""
    rank: int = 0
    pic: str = ""


@dcs.dataclass(slots=True)
class UserThread:
    """用户近期主题帖。"""

    tid: int = 0
    title: str = ""
    fname: str = ""
    reply_num: int = 0
    view_num: int = 0
    agree_num: int = 0
    create_time: int = 0
    url: str = ""


@dcs.dataclass(slots=True)
class UserProfile:
    """``user`` 命令的返回体。"""

    user_id: int = 0
    user_name: str = ""
    nick_name: str = ""
    portrait: str = ""
    level: int = 0
    gender: str = "unknown"
    ip: str = ""
    age: float = 0.0
    post_num: int = 0
    thread_num: int = 0
    agree_num: int = 0
    fan_num: int = 0
    follow_num: int = 0
    forum_num: int = 0
    sign: str = ""
    url: str = ""
    threads: list[UserThread] = dcs.field(default_factory=list)
    channel: str = "aiotieba"
    degraded_from: str | None = None

    @property
    def display_name(self) -> str:
        return self.nick_name or self.user_name or str(self.user_id)
