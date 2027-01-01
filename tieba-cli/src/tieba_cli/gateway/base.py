"""Gateway 协议：读通道的统一抽象。

由 :class:`tieba_cli.gateway.aiotieba_gateway.AiotiebaGateway` 实现；
渲染层与服务层只依赖这个接口，不依赖具体实现。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..models import ForumPage, HotTopic, SearchPage, ThreadDetail, UserProfile


@runtime_checkable
class Gateway(Protocol):
    """所有读通道必须实现的接口。"""

    async def start(self) -> None:
        """建立底层连接（幂等）。"""

    async def close(self) -> None:
        """释放底层连接。"""

    async def forum_threads(self, kw: str, sort: str, page: int, limit: int) -> ForumPage:
        """吧内帖子列表。``sort`` ∈ {latest, hot, reply}。"""

    async def thread(self, tid: int, page: int, floors: int, comments: int) -> ThreadDetail:
        """帖子详情：主楼 + 楼层 + 楼中楼。"""

    async def search(self, q: str, forum: str | None, page: int, limit: int) -> SearchPage:
        """吧内 / 全站搜索。"""

    async def hot(self, limit: int) -> list[HotTopic]:
        """全站热议榜。"""

    async def user(self, target: str, limit: int) -> UserProfile:
        """用户资料 + 近期主题帖。"""
