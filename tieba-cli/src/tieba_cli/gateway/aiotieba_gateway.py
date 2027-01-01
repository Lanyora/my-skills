"""读通道：``aiotieba.Client()``（匿名）封装。

排序枚举的实测语义：

* ``ThreadSortType.CREATE = 1``：按发帖时间倒序（最新），支持 ``pn``/``rn``，
  置顶帖（``is_top``）会被插在列表最前；
* ``ThreadSortType.REPLY = 6``：按最后回复时间倒序，同样支持分页；
* ``ThreadSortType.HOT = 3``：吧内热门，**忽略 ``rn`` 固定返回 30 条**且不支持翻页，
  因此 hot 排序在 Gateway 层按 ``limit`` 截断，``has_more=False``。

楼层排序（``PostSortType``）实测：

* ``ASC = 0``：楼层号升序，**唯一能稳定拿到正确 ``floor`` 字段**的排序；
* ``DESC = 1``：楼层号倒序，``floor`` 也正确；
* ``HOT = 2``：返回热门楼层，但 ``floor`` 恒为 0 且点赞数并非降序，
  不能用来渲染“N 楼”；brief 改为取 ASC 后本地按点赞排序。

传输兼容（https→http、连接器 AF_UNSPEC）见 :mod:`tieba_cli.gateway.app_transport`；
数据映射在 :mod:`tieba_cli.gateway.mapping`，热榜直连在
:mod:`tieba_cli.gateway.hot_client`。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import aiotieba
from aiotieba import PostSortType, ThreadSortType

from ..config import Settings
from ..errors import (
    INTERNAL_ERROR,
    INVALID_ARGUMENT,
    LOGIN_REQUIRED,
    USER_NOT_FOUND,
    ToolError,
)
from ..models import ForumInfo, ForumPage, HotTopic, SearchPage, ThreadDetail, UserProfile, UserThread
from ..target import parse_user_target
from .app_transport import (
    DEGRADED_HTTPS_APP,
    app_scheme_patch_active,
    install_app_http_scheme_patch,
    unspec_ip_family,
)
from .base import Gateway
from .hot_client import fetch_hot_topics
from .mapping import (
    build_thread_detail,
    to_forum_info,
    to_forum_thread,
    to_search_global,
    to_search_in_forum,
    to_command_error,
    to_user_thread,
    to_user_url,
)

_SORT_MAP: dict[str, ThreadSortType] = {
    "latest": ThreadSortType.CREATE,
    "reply": ThreadSortType.REPLY,
    "hot": ThreadSortType.HOT,
}


def _gender(value: Any) -> str:
    raw = getattr(value, "value", value)
    return {1: "male", 2: "female"}.get(raw, "unknown")


class AiotiebaGateway:
    """匿名 aiotieba 客户端 + 数据映射。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self._client: aiotieba.Client | None = None
        self._forum_cache: dict[str, tuple[float, ForumInfo]] = {}

    # ------------------------------------------------------------ 生命周期

    @property
    def client(self) -> aiotieba.Client:
        if self._client is None:
            raise ToolError(INTERNAL_ERROR, "Gateway 尚未启动（start() 未调用）", retryable=False)
        return self._client

    async def start(self) -> None:
        """创建长生命周期客户端（匿名：不传 BDUSS/STOKEN）。"""

        if self._client is not None:
            return
        if self.settings.app_scheme == "http":
            install_app_http_scheme_patch()
        timeout = aiotieba.TimeoutConfig(
            http_acquire_conn=max(self.settings.http_timeout, 4.0),
            http_connect=max(self.settings.http_timeout / 2, 3.0),
            http_read=self.settings.http_timeout,
        )
        client = aiotieba.Client(timeout=timeout)
        # aiotieba 写死 family=AF_INET；IPv4 TLS 可能不稳，用 AF_UNSPEC 让系统选路
        if self.settings.ip_family == "auto":
            with unspec_ip_family():
                await client.__aenter__()
        else:
            await client.__aenter__()
        self._client = client

    async def close(self) -> None:
        client, self._client = self._client, None
        self._forum_cache.clear()
        if client is not None:
            await client.close()

    # ------------------------------------------------------------ 内部辅助

    async def _call(self, factory: Any, context: str) -> Any:
        """带一次重试的调用：网络类错误重试，业务错误直接抛。"""

        attempts = max(1, self.settings.retry_attempts)
        last: ToolError | None = None
        for attempt in range(attempts):
            try:
                result = await factory()
            except Exception as err:  # noqa: BLE001 - 统一翻译成命令错误
                last = to_command_error(err)
                if last.retryable and attempt + 1 < attempts:
                    await asyncio.sleep(0.3 * (attempt + 1))
                    continue
                raise last from err

            err = getattr(result, "err", None)
            if err is None:
                return result
            last = to_command_error(err)
            if last.retryable and attempt + 1 < attempts:
                await asyncio.sleep(0.3 * (attempt + 1))
                continue
            raise last
        raise last or ToolError(INTERNAL_ERROR, f"{context} 调用失败", retryable=False)

    async def _forum_info(self, kw: str) -> ForumInfo | None:
        """吧资料（带 TTL 缓存，失败不影响帖子列表）。"""

        cached = self._forum_cache.get(kw)
        now = time.monotonic()
        if cached and cached[0] > now:
            return cached[1]
        try:
            forum = await self._call(lambda: self.client.get_forum(kw), "get_forum")
        except ToolError:
            return None
        info = to_forum_info(forum)
        self._forum_cache[kw] = (now + self.settings.forum_cache_ttl, info)
        return info

    # ------------------------------------------------------------ 只读接口

    async def forum_threads(self, kw: str, sort: str, page: int, limit: int) -> ForumPage:
        kw = (kw or "").strip()
        if not kw:
            raise ToolError(INVALID_ARGUMENT, "kw（吧名）不能为空", retryable=False)
        if sort not in _SORT_MAP:
            raise ToolError(
                "INVALID_ARGUMENT", f"sort 只支持 latest/hot/reply，收到 {sort!r}", retryable=False
            )
        page = max(1, int(page))
        limit = min(max(1, int(limit)), 50)

        result = await self._call(
            lambda: self.client.get_threads(kw, pn=page, rn=limit, sort=_SORT_MAP[sort]),
            "get_threads",
        )
        threads = [to_forum_thread(item, kw) for item in result.objs]
        if sort == "hot":  # HOT 固定 30 条且不支持翻页
            threads = threads[:limit]
            has_more, total_page = False, 1
        else:
            has_more, total_page = bool(result.page.has_more), result.page.total_page

        return ForumPage(
            forum=await self._forum_info(kw),
            threads=threads,
            kw=kw,
            sort=sort,
            page=page,
            has_more=has_more,
            total_page=total_page,
            channel="aiotieba",
        )

    async def thread(self, tid: int, page: int = 1, floors: int = 20, comments: int = 3) -> ThreadDetail:
        """帖子详情：主楼 + 楼层（可翻页）+ 每层前 ``comments`` 条楼中楼。"""

        tid = int(tid)
        page = max(1, int(page))
        page_size = min(max(2, int(floors)), 30)  # rn 必须 > 1；30 是接口页大小上限
        comment_limit = min(max(0, int(comments)), 10)

        # with_comments=False 时 aiotieba 会忽略 comment_rn 并打 WARN，所以按需传参
        comment_kwargs: dict[str, Any] = {}
        if comment_limit > 0:
            comment_kwargs = {
                "with_comments": True,
                "comment_sort_by_agree": True,
                "comment_rn": comment_limit,
            }

        result = await self._call(
            lambda: self.client.get_posts(
                tid, pn=page, rn=page_size, sort=PostSortType.ASC, **comment_kwargs
            ),
            "get_posts",
        )
        detail = build_thread_detail(
            result,
            tid=tid,
            page=page,
            comment_limit=comment_limit,
            degraded=DEGRADED_HTTPS_APP if app_scheme_patch_active() else None,
        )
        if page > 1:
            # aiotieba 在 pn>1 时用「当页首楼」合成 thread 头，create_time 会跟着页面漂
            # （实测同一帖 pn=1/2/5 分别是 2020-09 / 2020-09+5天 / 2021-05）。
            # 这不是主楼时间，宁可不给，也不能给错的。
            detail.create_time = 0
        return detail

    async def thread_pages(
        self,
        tid: int,
        page: int = 1,
        pages: int = 1,
        floors: int = 20,
        comments: int = 3,
        *,
        delay: float = 0.4,
        budget_chars: int = 60_000,
    ) -> ThreadDetail:
        """一次连读 ``page`` 起的 ``pages`` 页，合成一个 :class:`ThreadDetail`。

        为什么要这个：agent 逐页调用的代价不是内容，是**轮次**——每翻一页就是一次
        模型请求、一次全上下文重发。实测读一帖 36 页会把累计输入从 5 万推到 94 万。
        这里由服务端连读，间隔由代码控制（比 agent 猛刷更温和），一次调用交回一大块。

        两道上限：``pages`` 到 ``has_more=False`` 就停；累计正文超过 ``budget_chars``
        也提前停，并用 ``stopped_reason`` 说明原因。
        """

        tid = int(tid)
        start = max(1, int(page))
        wanted = max(1, int(pages))
        merged: ThreadDetail | None = None
        used = 0
        read = 0
        stopped: str | None = None

        for offset in range(wanted):
            detail = await self.thread(tid, start + offset, floors, comments)
            read += 1
            if merged is None:
                merged = detail
            else:
                merged.floors.extend(detail.floors)
                merged.total_page = detail.total_page
                merged.has_more = detail.has_more
            used += sum(len(floor.text or "") for floor in detail.floors)
            if not detail.has_more:
                break
            if used >= budget_chars:
                stopped = f"正文累计 {used} 字超过预算 {budget_chars}"
                break
            if offset + 1 < wanted:
                await asyncio.sleep(max(0.0, delay))

        assert merged is not None
        merged.page = start
        merged.pages_read = read
        merged.stopped_reason = stopped
        return merged

    async def thread_sampled(
        self,
        tid: int,
        *,
        samples: int = 3,
        floors: int = 30,
        comments: int = 0,
        delay: float = 0.35,
    ) -> ThreadDetail:
        """有界抽样读帖：第 1 页 + 最后一页 + 中间等距几页。

        给 ``digest`` 命令用。**不承诺读完**——一个几万回复的帖子有上千页，
        真读完既慢又必被风控。抽样页数写进 ``sampled_pages``，调用方据此说明覆盖率。
        """

        tid = int(tid)
        first = await self.thread(tid, 1, floors, comments)
        total = max(1, int(first.total_page or 1))
        wanted = max(1, int(samples))

        if total <= wanted:
            pages = list(range(1, total + 1))
        else:
            pages = [1]
            inner = wanted - 2
            if inner > 0:
                step = (total - 1) / (inner + 1)
                pages += [max(2, min(total - 1, round(1 + step * index))) for index in range(1, inner + 1)]
            pages.append(total)
            pages = sorted({page for page in pages if 1 <= page <= total})

        merged = first
        for offset, page in enumerate(pages):
            if page == 1:
                continue
            if offset:
                await asyncio.sleep(max(0.0, delay))
            detail = await self.thread(tid, page, floors, comments)
            merged.floors.extend(detail.floors)
            merged.has_more = detail.has_more

        merged.sampled_pages = pages
        merged.pages_read = len(pages)
        merged.total_page = total
        return merged

    async def search(self, q: str, forum: str | None, page: int = 1, limit: int = 20) -> SearchPage:
        q = (q or "").strip()
        if not q:
            raise ToolError(INVALID_ARGUMENT, "q（搜索词）不能为空", retryable=False)
        page = max(1, int(page))
        limit = min(max(1, int(limit)), 50)

        if forum:
            result = await self._call(
                lambda: self.client.search_in_forum(forum, q, pn=page, rn=limit),
                "search_in_forum",
            )
            return SearchPage(
                q=q,
                forum=forum,
                results=[to_search_in_forum(item) for item in result.objs],
                page=page,
                has_more=bool(result.page.has_more),
                channel="aiotieba:search_in_forum",
            )

        try:
            result = await self._call(
                lambda: self.client.search_global(q, pn=page, rn=limit), "search_global"
            )
        except ToolError as err:
            # 网络/风控失败时尝试“把 q 当吧名”做吧内搜索，显式标注降级来源
            fallback = await self._search_in_forum_fallback(q, page, limit)
            if fallback is not None:
                return fallback
            raise err

        if not result.objs:
            # 匿名全站搜索是“200 + errno 0 + 空列表(blank_type=1)”，不能当“没结果”
            raise ToolError(
                LOGIN_REQUIRED,
                "全站搜索匿名返回空列表（blank_type=1），需要登录 BDUSS 才能用；"
                "可改用 forum 参数做吧内搜索",
                retryable=False,
                details={"q": q, "hint": "传 forum=<吧名> 走吧内搜索"},
            )
        return SearchPage(
            q=q,
            forum=None,
            results=[to_search_global(item) for item in result.objs],
            page=page,
            has_more=bool(result.has_more),
            channel="aiotieba:search_global",
        )

    async def _search_in_forum_fallback(self, q: str, page: int, limit: int) -> SearchPage | None:
        """全站搜索不可用时的兜底：把 q 当吧名做吧内搜索。"""

        try:
            result = await self._call(
                lambda: self.client.search_in_forum(q, q, pn=page, rn=limit), "search_in_forum"
            )
        except ToolError:
            return None
        if not result.objs:
            return None
        return SearchPage(
            q=q,
            forum=q,
            results=[to_search_in_forum(item) for item in result.objs],
            page=page,
            has_more=bool(result.page.has_more),
            channel="aiotieba:search_in_forum",
            degraded_from="search_global",
        )

    async def hot(self, limit: int = 20) -> list[HotTopic]:
        return await fetch_hot_topics(
            min(max(1, int(limit)), 30), timeout=self.settings.hot_timeout
        )

    async def user(self, target: str, limit: int = 10) -> UserProfile:
        ident = parse_user_target(target)
        limit = min(max(1, int(limit)), 30)

        info = await self._call(lambda: self.client.get_user_info(ident), "get_user_info")
        if not getattr(info, "user_id", 0):
            raise ToolError(
                USER_NOT_FOUND,
                f"找不到用户 {target!r}：贴吧昵称无法直接查询，请改用用户名、数字 uid"
                "（帖子 JSON 里的 author_id 就是）、或 /home/main?un=... 主页链接",
                retryable=False,
            )

        threads: list[UserThread] = []
        degraded: str | None = None
        try:
            listing = await self._call(
                lambda: self.client.get_user_threads(info.user_id, pn=1), "get_user_threads"
            )
            threads = [to_user_thread(item) for item in listing.objs[:limit]]
        except ToolError:
            degraded = "user_threads"  # 资料拿到了，近期帖子拿不到

        return UserProfile(
            user_id=info.user_id,
            user_name=info.user_name,
            nick_name=info.nick_name_new,
            portrait=info.portrait,
            level=info.glevel,
            gender=_gender(getattr(info, "gender", 0)),
            ip=info.ip,
            age=float(info.age or 0),
            post_num=info.post_num,
            thread_num=info.thread_num,
            agree_num=info.agree_num,
            fan_num=info.fan_num,
            follow_num=info.follow_num,
            forum_num=info.forum_num,
            sign=info.sign,
            url=to_user_url(info),
            threads=threads,
            channel="aiotieba",
            degraded_from=degraded,
        )


__all__ = ["AiotiebaGateway", "Gateway"]
