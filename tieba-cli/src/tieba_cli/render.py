"""渲染层：紧凑 Markdown + 末尾 JSON fenced block。

约定：

* 正文是可读 Markdown，需要机器消费的字段放在最后的 ```json 块；
* 本模块不依赖 Gateway 实现，纯函数、可单测。
"""

from __future__ import annotations

import json
from datetime import datetime
from collections import Counter
from typing import Any, Sequence

from .errors import INVALID_ARGUMENT, ToolError
from .models import ForumInfo, ForumPage, ThreadDetail, ThreadFloor, as_dict
from .target import clean_links

JSON_FENCE = "```json"

#: JSON 用什么形状：**列式**（表头 + 二维数组），不是对象数组。
#:
#: 原来每层楼都是一个字典，``"author_id":`` ``"create_time":`` ``"is_thread_author":``
#: 这些键名要重复 30 遍。实测键名占了 JSON 的 60% 以上，而正文只占 6%。改成列式后
#: 字段一个不少，体积降 40%。规矩：``X_cols`` 是表头，``X[i][j]`` 对应 ``X_cols[j]``。
THREAD_COLS = (
    "tid", "title", "author", "author_id", "reply_num", "view_num",
    "agree_num", "create_time", "last_time", "is_top", "is_good", "url", "text",
)
#: 列序约定（**两表共享前缀**）：
#:
#:     0 身份列（floors 是 floor=第几楼 / comments 是 parent_floor=回复的第几楼）
#:     1 pid  2 author  3 author_id  4 text  5 images  6 create_time
#:
#: 前 7 列两张表**完全对齐**，只有一个例外：第 0 列的语义不同（自己楼层号 vs 父楼层号），
#: 所以名字也刻意不同。表专属字段一律排在 7 之后：
#: floors 是 level/agree_num/reply_num/is_thread_author，comments 是 reply_to。
#:
#: 这个对齐是硬约束，由 ``tests/test_render_columns.py`` 断言。曾经 floors 的 text 在
#: 第 5 列、comments 的 text 在第 4 列，写死下标就会静默取到 create_time——不报错、
#: 只是值是错的，最难查的那种 bug。
FLOOR_COLS = (
    "floor", "pid", "author", "author_id", "text", "images", "create_time",
    "level", "agree_num", "reply_num", "is_thread_author",
)
#: 楼中楼扁平化成第二张表，用 ``parent_floor`` 指回父楼，不嵌套。
COMMENT_COLS = (
    "parent_floor", "pid", "author", "author_id", "text", "images", "create_time",
    "reply_to",
)
#: 折叠段的摘要列名用 ``summary``——它存的是「d×174」这种摘要，不是正文，
#: 不能和 ``text`` 同名。
RUN_COLS = ("from", "to", "count", "summary")


# ---------------------------------------------------------------- 通用辅助


def fmt_num(value: int | float | None) -> str:
    """把计数压缩成 ``1.2w`` / ``3.4k`` 风格。"""

    if value is None:
        return "-"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if num >= 100_000_000:
        return f"{num / 100_000_000:.1f}亿".replace(".0亿", "亿")
    if num >= 10_000:
        return f"{num / 10_000:.1f}w".replace(".0w", "w")
    if num >= 1_000:
        return f"{num / 1_000:.1f}k".replace(".0k", "k")
    return str(int(num))


def fmt_time(ts: int | None) -> str:
    """Unix 秒 → 本地 ``YYYY-MM-DD HH:MM``；0/None 显示 ``-``。"""

    if not ts:
        return "-"
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return "-"


def clean_text(text: str, limit: int = 300) -> str:
    """链接清洗 + 单行化 + 截断，避免正文破坏 Markdown 结构。"""

    if not text:
        return ""
    # 展示前把 /mo/q/checkurl?url=... 还原成真实外链（JSON 里保留原值）
    collapsed = " ".join(clean_links(str(text)).split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(0, limit - 1)] + "…"


def json_block(payload: dict[str, Any]) -> str:
    """生成末尾 JSON fenced block（防止内容里的 ``` 破坏围栏）。"""

    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    body = body.replace("```", "'''")
    return f"{JSON_FENCE}\n{body}\n```"


#: 输出形态：``both``（默认，Markdown + JSON）、``md``（只要正文）、``json``（只要数据）。
FORMATS = ("both", "md", "json")


def _norm_format(fmt: str | None) -> str:
    value = str(fmt or "both").strip().lower()
    if value in ("markdown", "text"):
        return "md"
    if value not in FORMATS:
        raise ToolError(
            INVALID_ARGUMENT, f"format 只支持 {'/'.join(FORMATS)}，收到 {fmt!r}", retryable=False
        )
    return value


def _compose(markdown: str, payload: dict[str, Any], fmt: str = "both") -> str:
    """``fmt="md"`` 时连 JSON 都不输出——纯阅读场景能再省六成。"""

    mode = _norm_format(fmt)
    if mode == "md":
        return markdown.rstrip()
    if mode == "json":
        return json_block(payload)
    return f"{markdown.rstrip()}\n\n{json_block(payload)}"


def _done(command: str, **payload: Any) -> dict[str, Any]:
    return {"ok": True, "command": command, **payload}


def _columns(items: Any, cols: Sequence[str]) -> list[list[Any]]:
    """把 dataclass 列表压成二维数组，字段名只在 ``*_cols`` 里出现一次。"""

    return [[getattr(item, col, None) for col in cols] for item in items]


#: 去水模式：``auto``（默认，只折短文本的高重复）、``off``（全留）、``all``（更激进）。
DEDUPE_MODES = ("auto", "off", "all")
#: 超过这个长度的文本永不折叠——一堆长句相同可能是复读，也可能是正常表态，判错代价太大。
DEDUPE_MAX_LEN = 20
#: 不大于这个长度的算"低信息"，连续出现就按刷屏处理（``顶``/``dd``/``6``/``3``）。
DEDUPE_LOWINFO_LEN = 4
#: 低信息连续多少条才折叠（实测水楼一页 30 层几乎全是，8 条已经不可能是正常对话）。
DEDUPE_LOWINFO_RUN = 8
#: 中等长度文本完全相同连续多少条才折叠。
DEDUPE_SAME_RUN = 10


def _group_key(text: str, mode: str) -> tuple[str, str] | None:
    """这一层属于哪种可折叠段。``None`` = 不可折。

    贴吧水楼的真实形态**不是**"完全相同的文字重复"，而是"短文本混杂刷屏"——
    实测真爱楼一页 30 层是 ``顶``×12 + ``dd``×16 交替，水楼是 ``6``×26 + ``3``×4。
    所以按"低信息连续段"分组，而不是按完全相同。
    """

    if mode == "off":
        return None
    trimmed = text.strip()
    length = len(trimmed)
    if not length:
        return ("lowinfo", "")  # 纯空楼也算无信息
    if length <= DEDUPE_LOWINFO_LEN:
        return ("lowinfo", "")
    if length <= DEDUPE_MAX_LEN:
        return ("same", trimmed)
    return None


def _run_threshold(key: tuple[str, str], mode: str) -> int:
    kind, _ = key
    if mode == "all":
        return 3
    return DEDUPE_LOWINFO_RUN if kind == "lowinfo" else DEDUPE_SAME_RUN


def _summarize_run(items: Any) -> str:
    """给折叠段配一句摘要：出现最多的几种文本 + 次数。"""

    counts = Counter(str(getattr(item, "text", "") or "").strip() or "（空）" for item in items)
    parts = [f"{text}×{count}" if count > 1 else text for text, count in counts.most_common(3)]
    if len(counts) > 3:
        parts.append(f"等 {len(counts)} 种")
    return "、".join(parts)


def _plan_floors(floors: Any, mode: str) -> tuple[list[Any], list[list[Any]]]:
    """把楼层列表切成「保留的楼」和「折叠的连续段」。

    返回 ``(plan, runs)``：``plan`` 是 ``("floor", f)`` / ``("run", [from,to,count,summary])``
    的序列；``runs`` 是给 JSON 用的二维数组。

    硬规则：**第 1 楼永不折叠**——主楼一旦被折，读者就看不到帖子在说什么了。
    """

    items = list(floors)
    if mode not in DEDUPE_MODES:
        raise ToolError(
            INVALID_ARGUMENT, f"dedupe 只支持 {'/'.join(DEDUPE_MODES)}，收到 {mode!r}", retryable=False
        )
    plan: list[tuple[str, Any]] = []
    runs: list[list[Any]] = []
    index = 0
    while index < len(items):
        current = items[index]
        is_main = int(getattr(current, "floor", 0) or 0) == 1
        key = None if is_main else _group_key(str(getattr(current, "text", "") or ""), mode)
        if key is None:
            plan.append(("floor", current))
            index += 1
            continue
        end = index
        while end + 1 < len(items):
            nxt = items[end + 1]
            if int(getattr(nxt, "floor", 0) or 0) == 1:
                break
            if _group_key(str(getattr(nxt, "text", "") or ""), mode) != key:
                break
            end += 1
        group = items[index : end + 1]
        if len(group) >= _run_threshold(key, mode):
            run = [
                int(getattr(current, "floor", 0) or 0),
                int(getattr(items[end], "floor", 0) or 0),
                len(group),
                _summarize_run(group),
            ]
            runs.append(run)
            plan.append(("run", run))
            index = end + 1
        else:
            plan.append(("floor", current))
            index += 1
    return plan, runs


def _comment_rows(detail: ThreadDetail) -> list[list[Any]]:
    """楼中楼摊平成一张表，每行带上父楼号。"""

    rows: list[list[Any]] = []
    for floor in detail.floors:
        for comment in getattr(floor, "comments", None) or []:
            rows.append(
                [
                    floor.floor,          # parent_floor：回复的是第几楼
                    comment.pid,
                    comment.author,
                    comment.author_id,
                    comment.text,
                    comment.images,
                    comment.create_time,
                    comment.reply_to,
                ]
            )
    return rows


# ---------------------------------------------------------------- 错误


def render_error(error: ToolError, *, command: str = "") -> str:
    """统一的失败输出：Markdown 提示 + ``{"ok": false, "error": {...}}``。"""

    payload = {"ok": False, "command": command, "error": error.to_dict()}
    detail = ""
    if error.details:
        detail = " " + json.dumps(error.details, ensure_ascii=False)
    markdown = (
        f"**{command or 'tieba'} 失败**：`{error.code}`\n\n"
        f"{clean_text(error.message, 400)}{detail}\n\n"
        f"retryable: {str(error.retryable).lower()}"
    )
    return _compose(markdown, payload)


# ---------------------------------------------------------------- 吧列表


_THREAD_SORT_LABEL = {"latest": "最新", "hot": "热门", "reply": "按回复"}


def _forum_header(info: ForumInfo | None, kw: str) -> str:
    if info is None or not info.fname:
        from .target import forum_url

        return f"## {kw} 吧\n- 链接: {forum_url(kw)}"
    lines = [
        f"## {info.fname} 吧",
        f"- 关注 {fmt_num(info.member_num)} · 帖 {fmt_num(info.post_num)} · 主题 {fmt_num(info.thread_num)}",
    ]
    if info.slogan:
        lines.append(f"- 简介: {clean_text(info.slogan, 120)}")
    if info.category:
        lines.append(f"- 分类: {info.category}/{info.subcategory}")
    lines.append(f"- 链接: {info.url}")
    return "\n".join(lines)


def render_forum(page: ForumPage, *, fmt: str = "both") -> str:
    label = _THREAD_SORT_LABEL.get(page.sort, page.sort)
    lines = [_forum_header(page.forum, page.kw), f"\n### {label} · 第 {page.page} 页 · {len(page.threads)} 条"]
    if not page.threads:
        lines.append("_没有拿到帖子（可能被风控静默降级）_")
    for index, thread in enumerate(page.threads, start=1):
        flags = []
        if thread.is_top:
            flags.append("置顶")
        if thread.is_good:
            flags.append("精品")
        flag = f"[{'/'.join(flags)}] " if flags else ""
        meta = f"{thread.author or '-'} · 回复 {fmt_num(thread.reply_num)} · 浏览 {fmt_num(thread.view_num)}"
        if thread.last_time:
            meta += f" · {fmt_time(thread.last_time)}"
        lines.append(f"{index}. {flag}[{clean_text(thread.title, 80)}]({thread.url}) — {meta}")
    if page.degraded_from:
        lines.append(f"\n> 降级：{page.degraded_from}")

    payload = _done(
        "forum",
        kw=page.kw,
        sort=page.sort,
        page=page.page,
        channel=page.channel,
        forum=as_dict(page.forum) if page.forum else None,
        threads_cols=list(THREAD_COLS),
        threads=_columns(page.threads, THREAD_COLS),
        has_more=page.has_more,
        total_page=page.total_page,
    )
    if page.degraded_from:
        payload["degraded_from"] = page.degraded_from
    return _compose("\n".join(lines), payload, fmt)


# ---------------------------------------------------------------- 凭据 / 写操作


def render_auth(status: dict[str, Any]) -> str:
    lines = [
        "## 凭据状态",
        f"- 读通道: {status.get('read', 'missing')}（aiotieba 匿名）",
        f"- claw（TB_TOKEN）: {status.get('claw', 'missing')}",
        f"- bduss: {status.get('bduss', 'missing')}",
        f"- 凭据文件: {status.get('credentials_path', '-')}（存在: {str(status.get('credentials_present')).lower()}）",
    ]
    masked = status.get("masked") or {}
    shown = {key: value for key, value in masked.items() if value}
    if shown:
        lines.append(f"- 摘要: {json.dumps(shown, ensure_ascii=False)}")
    risk = status.get("risk") or {}
    if risk.get("paused"):
        lines.append(
            f"- **风控熔断中**: {risk.get('reason', '')}（code={risk.get('code', 0)}），"
            f"还有约 {risk.get('retry_after', 0)}s；期间写操作一律 `RISK_PAUSED`"
        )
        lines.append("  - 人工处理完官方验证后可用 `tieba auth resume --confirm` 提前解除")
    else:
        lines.append("- 风控熔断: 未触发")
    payload = _done("auth", **status)
    return _compose("\n".join(lines), payload)


# ---------------------------------------------------------------- 帖子详情


#: 截断标记：截断时必须显式标注，不能悄悄截。
TRUNCATED = "…（已截断）"


def _floor_markdown(floor: ThreadFloor) -> list[str]:
    """单个楼层的 Markdown 片段。"""

    flags = ["楼主"] if floor.is_thread_author else []
    meta = [f"👍{fmt_num(floor.agree_num)}", fmt_time(floor.create_time)]
    if floor.level:
        meta.insert(0, f"Lv.{floor.level}")
    meta = flags + meta
    lines = [f"**[{floor.floor}楼] {floor.author or '-'}** · {' · '.join(meta)}"]
    if floor.text:
        lines.append(clean_text(floor.text, 800))
    for image in floor.images:
        lines.append(f"![]({image})")
    for comment in floor.comments:
        reply = f" 回复 {comment.reply_to}" if comment.reply_to else ""
        lines.append(f"  - {comment.author or '-'}{reply}: {clean_text(comment.text, 160)}")
    hidden = max(0, (floor.reply_num or 0) - len(floor.comments))
    if hidden:
        lines.append(f"  - _……还有 {hidden} 条楼中楼未展开_")
    return lines


def render_thread(
    detail: ThreadDetail, *, comments: int = 3, fmt: str = "both", dedupe: str = "auto"
) -> str:
    """``thread``：主楼 + 楼层 + 楼中楼。

    ``dedupe="auto"`` 会把「连续多条一模一样的短文本」折叠成一行（贴吧水楼的常态：
    几十层全是 ``d``）。被折叠的楼层不会消失，JSON 的 ``runs`` 里记着区间和条数；
    要看原文传 ``--dedupe off``。
    """

    plan, runs = _plan_floors(detail.floors, dedupe)

    lines = [
        f"# {clean_text(detail.title, 120) or f'主题帖 {detail.tid}'}",
        f"- 吧: {detail.fname or '-'} · 作者: {detail.author or '-'} · {fmt_time(detail.create_time)}",
        f"- 回复 {fmt_num(detail.reply_num)} · 浏览 {fmt_num(detail.view_num)} · 赞 {fmt_num(detail.agree_num)}",
        f"- 链接: {detail.url}",
    ]
    if detail.content:
        lines.append(f"\n## 主楼\n{detail.content}")
    for image in detail.images:
        lines.append(f"![]({image})")

    visible = [item for kind, item in plan if kind == "floor" and getattr(item, "floor", 0) != 1]
    pages_read = int(getattr(detail, "pages_read", 1) or 1)
    if pages_read > 1:
        span = f"第 {detail.page}–{detail.page + pages_read - 1} 页"
    else:
        span = f"第 {detail.page} 页"
    requested = int(getattr(detail, "requested_pages", 1) or 1)
    if requested > pages_read:
        span = f"{span}，请求 {requested} 页只拿到 {pages_read} 页"
    if visible or runs:
        lines.append(f"\n## 楼层（{span} / 共 {detail.total_page or '?'} 页）")
    for kind, item in plan:
        if kind == "run":
            start, end, count, text = item
            lines.append("")
            lines.append(
                f"_第 {start}–{end} 楼：{count} 条无信息回复已折叠（{clean_text(text, 40)}）；"
                f"要看原文用 dedupe=off_"
            )
            continue
        if getattr(item, "floor", 0) == 1:
            continue
        lines.append("")
        lines.extend(_floor_markdown(item))
    stopped = getattr(detail, "stopped_reason", None)
    if stopped:
        lines.append(f"\n_在 {span} 处提前停下：{stopped}_")
    if detail.has_more:
        nxt = detail.page + pages_read
        lines.append(f"\n_还有下一页：page={nxt}（可继续用 pages=N 连读）_")
    if detail.degraded_from:
        lines.append(f"\n> 降级：{detail.degraded_from}")

    kept = [item for kind, item in plan if kind == "floor"]
    payload = _done(
        "thread",
        tid=detail.tid,
        title=detail.title,
        fname=detail.fname,
        author=detail.author,
        author_id=detail.author_id,
        url=detail.url,
        create_time=detail.create_time,
        reply_num=detail.reply_num,
        view_num=detail.view_num,
        agree_num=detail.agree_num,
        content=detail.content,
        images=detail.images,
        floors_cols=list(FLOOR_COLS),
        floors=_columns(kept, FLOOR_COLS),
        runs_cols=list(RUN_COLS),
        runs=runs,
        deduped=sum(run[2] for run in runs),
        dedupe_note=(
            f"已折叠 {sum(run[2] for run in runs)} 层无信息回复，原文用 dedupe=off"
            if runs
            else ""
        ),
        comments_cols=list(COMMENT_COLS),
        comments=_comment_rows(detail),
        floor_count=len(detail.floors),
        page=detail.page,
        pages_read=pages_read,
        stopped_reason=stopped,
        total_page=detail.total_page,
        has_more=detail.has_more,
        channel=detail.channel,
    )
    if detail.degraded_from:
        payload["degraded_from"] = detail.degraded_from
    return _compose("\n".join(lines), payload, fmt)


# ---------------------------------------------------------------- brief


def _brief_header(detail: ThreadDetail) -> str:
    return "\n".join(
        [
            f"# {clean_text(detail.title, 100) or f'主题帖 {detail.tid}'}",
            f"- {detail.fname or '-'}吧 · {detail.author or '-'} · {fmt_time(detail.create_time)}",
            f"- 回复 {fmt_num(detail.reply_num)} · 浏览 {fmt_num(detail.view_num)} · 赞 {fmt_num(detail.agree_num)}",
            f"- {detail.url}",
        ]
    )


def render_brief(
    detail: ThreadDetail, *, max_chars: int = 4000, fmt: str = "both", sort: str = "hot"
) -> str:
    """``brief``：≤ ``max_chars`` 的紧凑摘要素材。

    结构：标题 / 作者 / 发布时间 / 统计 / 正文 / 按点赞排序的热楼层 / 图片 URL /
    原帖链接。任何截断都会留下 :data:`TRUNCATED` 标记。
    """

    max_chars = min(max(600, int(max_chars)), 20_000)
    mode = str(sort or "hot").strip().lower()
    if mode not in ("hot", "new", "both"):
        raise ToolError(
            INVALID_ARGUMENT, f"sort 只支持 hot/new/both，收到 {sort!r}", retryable=False
        )
    # 只按点赞排会把时间线打平：一个 10 月的老帖能顶掉今天的新楼层。
    # sort="new" 按楼层号取最新的；"both" 两种各给几层。
    candidates = [floor for floor in detail.floors if floor.floor != 1]
    hot_floors = sorted(
        candidates, key=lambda item: (item.agree_num, item.reply_num), reverse=True
    )
    if mode == "new":
        hot_floors = sorted(candidates, key=lambda item: item.floor, reverse=True)
    elif mode == "both":
        newest = sorted(candidates, key=lambda item: item.floor, reverse=True)[:3]
        hot = [floor for floor in hot_floors[:5] if floor.floor not in {f.floor for f in newest}]
        hot_floors = newest + hot

    payload: dict[str, Any] = _done(
        "brief",
        tid=detail.tid,
        title=detail.title,
        url=detail.url,
        fname=detail.fname,
        author=detail.author,
        create_time=detail.create_time,
        reply_num=detail.reply_num,
        view_num=detail.view_num,
        agree_num=detail.agree_num,
        # 与“实际参与热楼层排序”的楼层数对齐（不含主楼）
        floors_fetched=len(hot_floors),
        images=detail.images[:5],
        hot_floors_cols=["floor", "author", "agree_num"],
        hot_floors=[[item.floor, item.author, item.agree_num] for item in hot_floors[:5]],
        max_chars=max_chars,
        truncated=False,
        channel=detail.channel,
    )
    if detail.degraded_from:
        payload["degraded_from"] = detail.degraded_from

    # max_chars 很小时 JSON 本身就占满预算：先瘦身 payload，再算正文预算。
    compact = len(json_block(payload)) + 160 > max_chars
    if compact:
        payload["images"] = []
        payload["hot_floors"] = []
    truncated = compact

    # 预留 JSON block（+40 字节给 truncated 字段翻转等变化）
    budget = max(200, max_chars - len(json_block(payload)) - 40)

    body_text = clean_links(detail.content) or "（主楼无正文）"
    if len(body_text) > 1600:
        body_text = body_text[: 1600 - len(TRUNCATED)] + TRUNCATED
        truncated = True

    header = _brief_header(detail)
    body_block = f"## 正文\n{body_text}"

    hot_blocks: list[str] = []
    if hot_floors:
        label = {"hot": "热楼层（按点赞）", "new": "最新楼层（按楼层号）", "both": "最新 + 热楼层"}[mode]
        hot_lines = [f"## {label}"]
        for floor in hot_floors[:8]:
            hot_lines.append(
                f"- [{floor.floor}楼] {floor.author or '-'} · 👍{fmt_num(floor.agree_num)}: "
                f"{clean_text(floor.text, 200)}"
            )
        hot_blocks = ["\n".join(hot_lines)]

    image_blocks: list[str] = []
    if detail.images:
        image_blocks = ["## 图片\n" + "\n".join(detail.images[:5])]

    blocks = [header, body_block, *hot_blocks, *image_blocks]
    # 超预算时先丢图片、再逐条砍热楼层；最后才硬截断正文。
    if len("\n\n".join(blocks)) > budget:
        blocks = [header, body_block, *hot_blocks]
        truncated = True
    while blocks and len("\n\n".join(blocks)) > budget and len(blocks) > 2:
        blocks.pop()
        truncated = True
    joined = "\n\n".join(blocks)
    if len(joined) > budget:
        joined = joined[: max(0, budget - len(TRUNCATED))] + TRUNCATED
        truncated = True

    payload["truncated"] = truncated
    final = _compose(joined, payload, fmt)
    if len(final) > max_chars:  # 极端兜底：JSON 本身超预算时压缩正文
        room = max(0, max_chars - len(json_block(payload)) - 2 - len(TRUNCATED))
        final = _compose(joined[:room] + TRUNCATED, payload, fmt)
    return final
