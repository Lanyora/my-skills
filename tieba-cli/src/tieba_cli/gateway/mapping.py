"""aiotieba 数据类 → 内部模型的映射（与网络调用分离，便于单测）。"""

from __future__ import annotations

import asyncio
from typing import Any

from aiotieba import ContentType
from aiotieba.exception import TiebaServerError

from ..errors import (
    FORUM_NOT_FOUND,
    INTERNAL_ERROR,
    NETWORK_ERROR,
    THREAD_UNAVAILABLE,
    TIEBA_ERROR,
    ToolError,
)
from ..models import (
    ForumInfo,
    ForumThread,
    SearchResult,
    ThreadComment,
    ThreadDetail,
    ThreadFloor,
    UserThread,
)
from ..target import post_url, strip_html, thread_url, user_url

#: aiotieba 的服务端错误码：3 = 吧不存在，4 = 帖子已删除/不可见。
CODE_FORUM_MISSING = 3
CODE_THREAD_MISSING = 4


def to_command_error(err: Exception) -> ToolError:
    """把 aiotieba 的异常 / 服务端 errno 翻译成命令层错误码。"""

    if isinstance(err, TiebaServerError):
        code = getattr(err, "code", 0)
        msg = getattr(err, "msg", str(err))
        if code == CODE_FORUM_MISSING:
            return ToolError(FORUM_NOT_FOUND, f"该吧不存在或还未建立：{msg}", retryable=False)
        if code == CODE_THREAD_MISSING:
            return ToolError(THREAD_UNAVAILABLE, f"帖子不存在或已被删除：{msg}", retryable=False)
        if code in {110001, 110002, 110003}:
            return ToolError(TIEBA_ERROR, f"贴吧服务端返回错误 {code}：{msg}", retryable=True)
        return ToolError(TIEBA_ERROR, f"贴吧接口错误 {code}：{msg}", retryable=False, details={"code": code})
    if isinstance(err, (asyncio.TimeoutError, TimeoutError)):
        return ToolError(NETWORK_ERROR, f"请求超时：{err}", retryable=True)
    text = str(err) or type(err).__name__
    if "timeout" in text.lower() or "timed out" in text.lower():
        return ToolError(NETWORK_ERROR, f"请求超时：{text}", retryable=True)
    return ToolError(INTERNAL_ERROR, f"{type(err).__name__}: {text}", retryable=False)


def extract_images(contents: Any) -> list[str]:
    """从内容碎片里抽图片 URL（原图 > 大图 > 小图）。"""

    urls: list[str] = []
    for image in getattr(contents, "imgs", None) or []:
        url = getattr(image, "origin_src", "") or getattr(image, "big_src", "") or getattr(image, "src", "")
        if url and url not in urls:
            urls.append(url)
    return urls


def to_thread_comment(comment: Any) -> ThreadComment:
    return ThreadComment(
        pid=comment.pid,
        author=comment.user.show_name,
        author_id=comment.user.user_id,
        text=strip_html(comment.contents.text),
        create_time=comment.create_time,
        reply_to=comment.reply_to_id,
        floor=comment.floor,
        images=extract_images(comment.contents),
    )


def to_thread_floor(post: Any, comment_limit: int) -> ThreadFloor:
    return ThreadFloor(
        floor=post.floor,
        pid=post.pid,
        author=post.user.show_name,
        author_id=post.user.user_id,
        level=post.user.level,
        text=strip_html(post.contents.text),
        images=extract_images(post.contents),
        agree_num=post.agree,
        reply_num=post.reply_num,
        create_time=post.create_time,
        is_thread_author=post.is_thread_author,
        comments=[to_thread_comment(item) for item in post.comments[:comment_limit]],
    )


def build_thread_detail(
    result: Any, *, tid: int, page: int, comment_limit: int, degraded: str | None
) -> ThreadDetail:
    """把 ``get_posts`` 的结果组装成 :class:`ThreadDetail`。"""

    posts = sorted(result.objs, key=lambda item: item.floor or 0)
    if not posts and page == 1:
        # 风控/删除都是“200 + 空列表”，必须按内容非空判定。
        raise ToolError(
            THREAD_UNAVAILABLE,
            "没有拿到任何楼层：帖子可能已被删除、隐藏，或被风控静默降级",
            retryable=True,
            details={"tid": tid, "page": page},
        )
    info = result.thread
    floors = [to_thread_floor(post, comment_limit) for post in posts]
    main = next((floor for floor in floors if floor.floor == 1), None)
    return ThreadDetail(
        tid=tid,
        title=info.title or f"主题帖 {tid}",
        fname=info.fname,
        author=info.user.show_name,
        author_id=info.user.user_id,
        create_time=info.create_time,
        reply_num=info.reply_num,
        view_num=info.view_num,
        agree_num=info.agree,
        url=thread_url(tid),
        content=main.text if main is not None else "",
        images=list(main.images) if main is not None else [],
        floors=floors,
        page=page,
        total_page=result.page.total_page,
        has_more=bool(result.page.has_more),
        channel="aiotieba",
        degraded_from=degraded,
    )


def to_forum_thread(item: Any, kw: str) -> ForumThread:
    return ForumThread(
        tid=item.tid,
        title=item.title,
        author=item.user.show_name,
        author_id=item.author_id,
        reply_num=item.reply_num,
        view_num=item.view_num,
        agree_num=item.agree,
        create_time=item.create_time,
        last_time=item.last_time,
        is_top=item.is_top,
        is_good=item.is_good,
        fname=item.fname or kw,
        url=thread_url(item.tid),
        text=strip_html(item.contents.text),
    )


def to_forum_info(forum: Any) -> ForumInfo:
    return ForumInfo(
        fid=forum.fid,
        fname=forum.fname,
        member_num=forum.member_num,
        post_num=forum.post_num,
        thread_num=forum.thread_num,
        slogan=forum.slogan,
        category=forum.category,
        subcategory=forum.subcategory,
        avatar=forum.small_avatar,
    )


def to_search_in_forum(item: Any) -> SearchResult:
    is_comment = getattr(item.content_type, "value", 0) == ContentType.COMMENT.value
    return SearchResult(
        tid=item.tid,
        title=item.title,
        author=item.show_name,
        reply_num=None,  # SearchInForum 不返回回复数
        fname=item.fname,
        url=post_url(item.tid, item.pid),
        text=strip_html(item.text),
        create_time=item.create_time,
        kind="comment" if is_comment else "post",
    )


def to_search_global(item: Any) -> SearchResult:
    return SearchResult(
        tid=item.tid,
        title=item.title,
        author=item.user.show_name,
        reply_num=item.post_num,
        fname=item.forum_name,
        url=post_url(item.tid, item.pid) if item.pid else thread_url(item.tid),
        text=strip_html(item.content),
        create_time=item.create_time,
        kind="thread",
    )


def to_user_thread(item: Any) -> UserThread:
    return UserThread(
        tid=item.tid,
        title=item.title,
        fname=item.fname,
        reply_num=item.reply_num,
        view_num=item.view_num,
        agree_num=item.agree,
        create_time=item.create_time,
        url=thread_url(item.tid),
    )


def to_user_url(info: Any) -> str:
    return user_url(info.user_name, info.portrait, info.user_id)


__all__ = [
    "to_command_error",
    "extract_images",
    "to_thread_comment",
    "to_thread_floor",
    "build_thread_detail",
    "to_forum_thread",
    "to_forum_info",
    "to_search_in_forum",
    "to_search_global",
    "to_user_thread",
    "to_user_url",
]
