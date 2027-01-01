"""编排层的输出：结构化素材包，零文案。"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..endpoints.models import AiSummary, CommentPage, Danmaku, Subtitle, Video


@dataclass
class Answer:
    kind: str                       # brief | debrief
    video: Video
    primary: str                    # subtitle | ai | audience | none
    subtitle: Subtitle | None = None
    ai: AiSummary | None = None
    danmaku: list[Danmaku] | None = None
    comments: CommentPage | None = None
    missing: list[str] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)
    steps: list[str] = field(default_factory=list)
    terms: list[dict] = field(default_factory=list)      # 弹幕词频
    keywords: list[dict] = field(default_factory=list)   # 评论热词
    controversy: list[dict] = field(default_factory=list)  # 争议候选
