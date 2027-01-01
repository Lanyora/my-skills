"""内容端口：数据层向编排层交付的素材包。

`SimpleProvider` 是占位实现（并发取数 + 记录缺失）；未来的 ASR / 画面 / 分析
只要实现同一个 `fetch`，上层不用改。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol

from ..endpoints import video as video_api
from ..endpoints.models import AiSummary, CommentPage, Danmaku, Subtitle, Video
from ..kernel.errors import BiliError
from ..transport import Transport


class Need(str, Enum):
    INFO = "info"
    SUBTITLE = "subtitle"
    AI = "ai"
    DANMAKU = "danmaku"
    COMMENTS = "comments"


@dataclass
class ContentBundle:
    video: Video
    subtitle: Subtitle | None = None
    ai: AiSummary | None = None
    danmaku: list[Danmaku] | None = None
    comments: CommentPage | None = None
    missing: list[str] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)


class ContentProvider(Protocol):
    async def fetch(self, bvid: str, *, page: int = 1, need: set[Need]) -> ContentBundle: ...


class SimpleProvider:
    """占位实现：并发拉取所需块，缺失只记录不抛错。"""

    def __init__(self, transport: Transport | None = None) -> None:
        self._transport = transport

    async def fetch(
        self, bvid: str, *, page: int = 1, need: set[Need] | None = None
    ) -> ContentBundle:
        need = need or {
            Need.INFO, Need.SUBTITLE, Need.AI, Need.DANMAKU, Need.COMMENTS
        }
        if not need:  # 空集合按全量处理，避免静默变成「只取 info」
            need = {Need.INFO, Need.SUBTITLE, Need.AI, Need.DANMAKU, Need.COMMENTS}

        # 只在需要时才创建协程，避免未 await 的 coroutine 警告；info 也进并发
        factories: dict[str, tuple[Need, object]] = {
            "info": (
                Need.INFO,
                lambda: video_api.info(bvid, page=page, transport=self._transport),
            ),
            "subtitle": (
                Need.SUBTITLE,
                lambda: video_api.subtitle(bvid, page=page, transport=self._transport),
            ),
            "ai": (
                Need.AI,
                lambda: video_api.ai(bvid, page=page, transport=self._transport),
            ),
            "danmaku": (
                Need.DANMAKU,
                lambda: video_api.danmaku(bvid, page=page, transport=self._transport),
            ),
            "comments": (
                Need.COMMENTS,
                lambda: video_api.comments(bvid, page=page, transport=self._transport),
            ),
        }
        selected = [(key, factory()) for key, (tag, factory) in factories.items() if tag in need]
        results = await asyncio.gather(*(coro for _, coro in selected), return_exceptions=True)

        collected: dict[str, object] = {}
        missing: list[str] = []
        for (key, _), result in zip(selected, results):
            if isinstance(result, BaseException):
                if key == "info":
                    raise result
                code = result.code if isinstance(result, BiliError) else type(result).__name__
                missing.append(f"{key}:{code}")
                continue
            collected[key] = result

        if "info" not in collected:
            raise BiliError("internal_error", "缺少视频元信息")
        return ContentBundle(
            video=collected["info"],  # type: ignore[arg-type]
            subtitle=collected.get("subtitle"),  # type: ignore[arg-type]
            ai=collected.get("ai"),  # type: ignore[arg-type]
            danmaku=collected.get("danmaku"),  # type: ignore[arg-type]
            comments=collected.get("comments"),  # type: ignore[arg-type]
            missing=missing,
            sources={key: type(self).__name__ for key in collected},
        )
