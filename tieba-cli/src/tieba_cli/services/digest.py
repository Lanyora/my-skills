"""``digest``：一次调用把一个吧的多个主题帖各取一段有界摘要。

逐帖读的代价主要是轮次：每个帖子一次请求，上下文与等待都会累积。digest 在单次
命令里完成首轮浏览，但**不承诺读完**：每帖只抽第 1 页、最后一页和中间等距页，
读了哪几页会写进结果。总字数按 ``max_chars`` 分配，截断会显式标注。
"""

from __future__ import annotations

from typing import Any, Sequence

from ..models import ThreadDetail, ThreadFloor
from ..render import _compose, _done, clean_text, fmt_num, fmt_time

#: 每帖保留的采样楼层数（挑点赞最高、且不是短水的）。
SAMPLE_FLOORS = 2
#: 短于此长度的楼层视为无信息，不进采样。
MIN_FLOOR_CHARS = 10


def _is_low_value(floor: ThreadFloor) -> bool:
    return len((floor.text or "").strip()) < MIN_FLOOR_CHARS


def _pick_floors(floors: Sequence[ThreadFloor], limit: int = SAMPLE_FLOORS) -> list[ThreadFloor]:
    """挑几层有内容的：按点赞降序，跳过主楼和短水。"""

    candidates = [f for f in floors if int(f.floor or 0) != 1 and not _is_low_value(f)]
    candidates.sort(key=lambda f: (f.agree_num, len(f.text or "")), reverse=True)
    return candidates[:limit]


def _repeat_summary(floors: Sequence[ThreadFloor], top: int = 3) -> str:
    """每页里重复最多的短文本，用来交代"这帖在刷什么"。"""

    from collections import Counter

    counts = Counter(
        (f.text or "").strip() or "（空）"
        for f in floors
        if len((f.text or "").strip()) <= 4
    )
    # 只报真正成规模的重复：一两条不算刷屏，报了只是噪声
    heavy = [(text, count) for text, count in counts.most_common(top) if count >= 3]
    if not heavy:
        return ""
    return "、".join(f"{text}×{count}" for text, count in heavy)


def _thread_block(index: int, detail: ThreadDetail, budget: int) -> list[str]:
    pages = detail.sampled_pages or [1]
    total = detail.total_page or len(pages)
    if total > len(pages):
        covered = "第 " + "、".join(str(p) for p in pages) + f" 页 / 共 {total} 页（抽样）"
    else:
        covered = f"全部 {total} 页（已读完）"
    lines = [
        f"### {index}. {clean_text(detail.title, 80) or f'主题帖 {detail.tid}'}",
        f"- 回复 {fmt_num(detail.reply_num)} · 浏览 {fmt_num(detail.view_num)} · 赞 {fmt_num(detail.agree_num)}"
        f" · 作者 {detail.author or '-'} · {fmt_time(detail.create_time)}",
        f"- 覆盖：{covered}",
    ]
    opener = clean_text(detail.content, 160) or "（主楼无正文）"
    lines.append(f"- 主楼：{opener}")

    repeats = _repeat_summary(detail.floors)
    if repeats:
        lines.append(f"- 刷屏内容：{repeats}")

    picked = _pick_floors(detail.floors)
    for floor in picked:
        lines.append(
            f"- 第 {floor.floor} 楼（{floor.author or '-'}，👍{floor.agree_num}）："
            f"{clean_text(floor.text, 120)}"
        )

    text = "\n".join(lines)
    if len(text) <= budget:
        return lines
    # 超预算：先砍采样楼层（最不重要），主楼必须留 —— 宁可把主楼截短
    keep = min(4, len(lines))
    trimmed = lines[:keep]
    trimmed.append("  _（本帖超出单帖预算，采样楼层已省略）_")
    joined = "\n".join(trimmed)
    if len(joined) <= budget:
        return trimmed
    # 还超：截短主楼那一行
    over = len(joined) - budget + 8
    opener_line = trimmed[3]
    if len(opener_line) > over + 20:
        trimmed[3] = opener_line[: max(20, len(opener_line) - over)] + "…"
    return trimmed


async def build_digest(
    gateway: Any,
    kw: str,
    *,
    threads: int = 10,
    samples: int = 3,
    max_chars: int = 8000,
    delay: float = 0.35,
) -> tuple[str, dict[str, Any]]:
    """读一个吧并生成摘要，返回 ``(markdown, payload)``。"""

    limit = max(1, min(int(threads), 30))
    per_thread_samples = max(1, min(int(samples), 10))
    budget = max(200, int(max_chars))

    page = await gateway.forum_threads(kw, "latest", 1, limit)
    rows: list[list[Any]] = []
    blocks: list[str] = []
    used = 0
    per_thread = max(220, budget // max(1, len(page.threads)))

    for index, item in enumerate(page.threads, start=1):
        detail = await gateway.thread_sampled(item.tid, samples=per_thread_samples, comments=0)
        block = _thread_block(index, detail, per_thread)
        text = "\n".join(block)
        if used + len(text) > budget and blocks:
            blocks.append(f"\n_（还有 {len(page.threads) - index + 1} 帖未展开：已达 {budget} 字预算）_")
            break
        blocks.append(text)
        used += len(text)
        rows.append(
            [
                detail.tid,
                detail.title,
                detail.author,
                detail.reply_num,
                len(detail.sampled_pages or [1]),
                detail.total_page,
                detail.url,
            ]
        )
        if delay and index < len(page.threads):
            import asyncio

            await asyncio.sleep(delay)

    markdown = "\n\n".join(
        [
            f"# {kw} 吧速览（{len(rows)} 帖，抽样）",
            f"- 主题数 {fmt_num(page.forum.thread_num) if page.forum else '?'}"
            f" · 会员 {fmt_num(page.forum.member_num) if page.forum else '?'}",
            f"- 说明：每帖只读第 1 页 + 最后页 + 中间等距若干页，**不是全文**；"
            "要看某帖用 `tieba thread <tid> --pages N`。",
            *blocks,
        ]
    )
    payload = _done(
        "digest",
        kw=kw,
        threads_count=len(rows),
        samples_per_thread=per_thread_samples,
        chars=len(markdown),
        truncated=len(rows) < len(page.threads),
        threads_cols=["tid", "title", "author", "reply_num", "pages_read", "total_page", "url"],
        threads=rows,
        note="抽样摘要，每帖未读完；原文用 tieba thread",
    )
    return markdown, payload


def render_digest(markdown: str, payload: dict[str, Any], fmt: str = "both") -> str:
    return _compose(markdown, payload, fmt)
