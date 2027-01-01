"""舆情聚合：弹幕词频、评论热词、争议候选（纯统计，不调模型）。"""

from __future__ import annotations

import logging
import re
from collections import Counter
from typing import Any

try:  # jieba 是可选加速；缺失时退回粗切分，保证 server 仍能启动
    import jieba

    jieba.setLogLevel(logging.ERROR)

    def _cut(text: str) -> list[str]:
        return jieba.lcut(text)

except ImportError:  # pragma: no cover - 取决于运行环境
    def _cut(text: str) -> list[str]:
        return re.findall(r"[\u4e00-\u9fa5]{2,}|[A-Za-z0-9]+", text)

_STOP = {
    "的", "了", "是", "我", "你", "他", "她", "它", "这", "那", "在", "有", "和", "就",
    "都", "也", "不", "吗", "啊", "吧", "呢", "哦", "嗯", "呀", "哈", "一个", "我们",
    "你们", "他们", "什么", "怎么", "这个", "那个", "可以", "还是", "就是", "没有",
    "但是", "然后", "因为", "所以", "如果", "真的", "感觉", "觉得", "自己", "现在",
    "已经", "不是", "这么", "那么", "一下", "有点", "一直", "知道", "看到", "时候",
    "而是", "不能", "不会", "可以", "可能", "应该", "需要", "直接", "这样", "那样",
    "这里", "那里", "认为", "我认", "你说", "我说", "这不", "那不", "虽然", "而且",
    "并且", "以及", "还有", "只是", "其实", "反正", "确实", "真的", "感觉", "觉得",
    "比较", "非常", "特别", "有点", "一点", "这种", "那种", "的话", "来说", "方面",
}

# 争议/反驳信号词：只用来挑候选，不下语义结论
_MARKERS = (
    "但是", "然而", "不同意", "反对", "质疑", "并不", "未必",
    "不敢苟同", "恰恰相反", "问题在于", "前提是", "未必吧",
)

_TOKEN_RE = re.compile(r"^[\u4e00-\u9fa5A-Za-z][\u4e00-\u9fa5A-Za-z0-9]*$")


def tokens(text: str) -> list[str]:
    out = []
    for token in _cut(text or ""):
        token = token.strip().lower()
        if len(token) < 2 or token in _STOP or not _TOKEN_RE.match(token):
            continue
        out.append(token)
    return out


def danmaku_terms(items: list[Any], *, top: int = 10) -> list[dict[str, Any]]:
    counts: Counter[str] = Counter()
    first: dict[str, float] = {}
    samples: dict[str, list[str]] = {}
    for item in items:
        for token in tokens(item.text):
            counts[token] += 1
            first[token] = min(first[token], item.t) if token in first else item.t
            bucket = samples.setdefault(token, [])
            text = item.text.strip()
            if len(bucket) < 2 and text not in bucket:
                bucket.append(text)
    return [
        {"term": term, "count": count, "first_t": round(first[term], 2),
         "samples": samples[term]}
        for term, count in counts.most_common(max(top, 0))
    ]


def comment_keywords(comments: list[Any], *, top: int = 10, max_chars: int = 100) -> list[dict[str, Any]]:
    counts: Counter[str] = Counter()
    example: dict[str, Any] = {}
    for comment in comments:
        seen = set()
        for token in tokens(comment.text):
            if token in seen:  # 同一条评论只计一次，避免长评论刷榜
                continue
            seen.add(token)
            counts[token] += 1
            example.setdefault(token, comment)
    out = []
    for term, count in counts.most_common(max(top, 0)):
        c = example[term]
        text = c.text if len(c.text) <= max_chars else c.text[: max_chars - 1] + "…"
        out.append({"term": term, "count": count, "example": text, "like": c.like})
    return out


def controversy(comments: list[Any], *, top: int = 5, min_signal: int = 5) -> list[dict[str, Any]]:
    """挑「像在反驳/补充」的高互动评论，只作为候选，不做语义判断。"""
    picked = []
    for c in comments:
        if not any(marker in c.text for marker in _MARKERS):
            continue
        if c.like < min_signal and c.replies < max(min_signal // 2, 2):
            continue
        picked.append(c)
    picked.sort(key=lambda c: (c.like + c.replies * 2), reverse=True)
    return [
        {
            "rpid": c.rpid,
            "text": c.text if len(c.text) <= 200 else c.text[:199] + "…",
            "like": c.like,
            "replies": c.replies,
            "markers": [m for m in _MARKERS if m in c.text][:3],
        }
        for c in picked[: max(top, 0)]
    ]
