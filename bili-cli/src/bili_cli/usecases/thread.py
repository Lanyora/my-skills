"""thread：把一条评论下的楼中楼整树翻页拼起来。

整树必须翻页（306 条 = 16 页），所以「读 total → 决定翻不翻」这一步放在 L3，
L4 只负责裁剪与打码。上限是拍的（5 页 / 100 条），因此必须显式回吐
``total`` / ``truncated`` / ``pages_fetched``，不能把上限藏起来。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..endpoints import video
from ..endpoints.models import Comment
from ..kernel.errors import BiliError
from ..transport import Transport


@dataclass
class ThreadTree:
    bvid: str
    oid: str
    root_rpid: str
    root: Comment | None
    items: list[Comment] = field(default_factory=list)  # 已按页顺序拼接（接口本身时间升序）
    total: int = 0
    size: int = 20
    pages_fetched: int = 0
    truncated: bool = False     # pages_fetched 用满仍 has_more，或后续页失败
    read_only: bool = False
    page: int = 1               # 起始页
    has_more: bool = False      # 已拿到的最后一页之后是否还有


async def build(
    bvid: str,
    rpid: str,
    *,
    max_items: int = 20,
    size: int = video.THREAD_PAGE_SIZE,
    page: int = 1,
    transport: Transport | None = None,
) -> ThreadTree:
    """翻页拼整树。

    第 1 页必须成功（失败直接抛，与 brief 对 info 的约定一致）；
    第 2 页起失败不抛，返回已拿到的部分并置 ``truncated=True``。
    """
    max_items = max(int(max_items), 1)
    size = min(max(int(size), 1), video.THREAD_PAGE_SIZE)
    pages = min(max(math.ceil(max_items / size), 1), video.THREAD_MAX_PAGES)
    start = max(int(page), 1)

    tree = ThreadTree(bvid=bvid, oid="", root_rpid=str(rpid), root=None, page=start)
    seen: set[str] = set()
    failed = False

    for offset in range(pages):
        try:
            chunk = await video.comment_thread(
                bvid, rpid, page=start + offset, size=size, transport=transport
            )
        except BiliError:
            if tree.pages_fetched == 0:
                raise
            failed = True
            break

        tree.pages_fetched += 1
        tree.oid = tree.oid or chunk.oid
        tree.root_rpid = chunk.root_rpid or tree.root_rpid
        if tree.root is None and chunk.root is not None:
            tree.root = chunk.root
        tree.total = chunk.total or tree.total
        tree.read_only = chunk.read_only
        tree.has_more = chunk.has_more
        tree.size = chunk.size

        for comment in chunk.items:
            # 接口抖动/新回复插入会让页边界重复，兜一层
            if comment.rpid in seen:
                continue
            seen.add(comment.rpid)
            tree.items.append(comment)

        if not chunk.has_more or len(tree.items) >= max_items:
            break

    tree.truncated = failed or (tree.has_more and tree.pages_fetched >= pages)
    return tree
