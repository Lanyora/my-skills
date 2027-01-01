"""brief：一次拿到「看懂」所需素材，按字幕 → AI → 弹幕/评论降级。"""

from __future__ import annotations

from .answer import Answer
from .content import ContentBundle, ContentProvider, Need, SimpleProvider


def _subtitle_has_text(bundle: ContentBundle) -> bool:
    sub = bundle.subtitle
    return bool(sub and sub.segments and any(seg.text.strip() for seg in sub.segments))


def _ai_has_content(bundle: ContentBundle) -> bool:
    ai = bundle.ai
    return bool(ai and (ai.summary.strip() or ai.outline))


def _audience_has_content(bundle: ContentBundle) -> bool:
    return bool(bundle.danmaku) or bool(bundle.comments and bundle.comments.items)


async def build(
    bvid: str, *, page: int = 1, provider: ContentProvider | None = None
) -> Answer:
    provider = provider or SimpleProvider()
    bundle = await provider.fetch(
        bvid,
        page=page,
        need={Need.INFO, Need.SUBTITLE, Need.AI, Need.DANMAKU, Need.COMMENTS},
    )

    # steps 只放决策码，中文文案由 L4 负责
    if _subtitle_has_text(bundle):
        primary, steps = "subtitle", ["subtitle"]
    elif _ai_has_content(bundle):
        primary, steps = "ai", ["ai_fallback"]
    elif _audience_has_content(bundle):
        primary, steps = "audience", ["audience_fallback"]
    else:
        primary, steps = "none", ["none"]

    return Answer(
        kind="brief",
        video=bundle.video,
        primary=primary,
        subtitle=bundle.subtitle,
        ai=bundle.ai,
        danmaku=bundle.danmaku,
        comments=bundle.comments,
        missing=bundle.missing,
        sources=bundle.sources,
        steps=steps,
    )
