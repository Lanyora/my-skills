"""debrief：只看观众反应（弹幕热区 + 评论），不要求字幕。"""

from __future__ import annotations

from .answer import Answer
from .audience import comment_keywords, controversy, danmaku_terms
from .content import ContentProvider, Need, SimpleProvider


async def build(
    bvid: str, *, page: int = 1, provider: ContentProvider | None = None
) -> Answer:
    provider = provider or SimpleProvider()
    bundle = await provider.fetch(
        bvid, page=page, need={Need.INFO, Need.DANMAKU, Need.COMMENTS}
    )

    steps = []
    if bundle.danmaku:
        steps.append("danmaku")
    if bundle.comments and bundle.comments.items:
        steps.append("comments")
    if not steps:
        steps.append("none")

    comments = list(bundle.comments.items) if bundle.comments else []
    return Answer(
        kind="debrief",
        terms=danmaku_terms(bundle.danmaku or [], top=20),
        keywords=comment_keywords(comments, top=20),
        controversy=controversy(comments, top=10),
        video=bundle.video,
        primary="audience" if steps != ["none"] else "none",
        danmaku=bundle.danmaku,
        comments=bundle.comments,
        missing=bundle.missing,
        sources=bundle.sources,
        steps=steps,
    )
