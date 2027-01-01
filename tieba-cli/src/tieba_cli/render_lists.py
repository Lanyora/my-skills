"""列表类命令（搜索 / 热榜 / 用户）的渲染。

与 :mod:`tieba_cli.render` 共用工具函数和输出契约，独立成模块以控制文件大小。
"""

from __future__ import annotations

from typing import Any, Sequence

from .models import HotTopic, SearchPage, UserProfile, as_dict
from .render import _columns, _compose, _done, clean_text, fmt_num, fmt_time

_GENDER = {"male": "男", "female": "女"}

SEARCH_COLS = (
    "tid", "title", "author", "reply_num", "fname", "url", "text", "create_time", "kind",
)
TOPIC_COLS = ("topic_id", "name", "discuss_num", "url", "desc", "rank", "pic")
USER_THREAD_COLS = ("tid", "title", "fname", "reply_num", "view_num", "agree_num", "create_time", "url")


# ---------------------------------------------------------------- 搜索


def render_search(page: SearchPage, *, fmt: str = "both") -> str:
    scope = f"吧内 {page.forum}" if page.forum else "全站"
    lines = [f"## 搜索「{page.q}」（{scope} · 第 {page.page} 页 · {len(page.results)} 条）"]
    if not page.results:
        lines.append("_没有结果_")
    for index, item in enumerate(page.results, start=1):
        meta = [item.author or "-"]
        if item.reply_num is not None:
            meta.append(f"回复 {fmt_num(item.reply_num)}")
        if item.fname:
            meta.append(f"{item.fname}吧")
        if item.create_time:
            meta.append(fmt_time(item.create_time))
        lines.append(f"{index}. [{clean_text(item.title, 80)}]({item.url}) — {' · '.join(meta)}")
        if item.text:
            lines.append(f"   - {clean_text(item.text, 140)}")
    if page.degraded_from:
        lines.append(f"\n> 降级：{page.degraded_from}")

    payload = _done(
        "search",
        q=page.q,
        forum=page.forum,
        page=page.page,
        channel=page.channel,
        results_cols=list(SEARCH_COLS),
        results=_columns(page.results, SEARCH_COLS),
        has_more=page.has_more,
    )
    if page.degraded_from:
        payload["degraded_from"] = page.degraded_from
    return _compose("\n".join(lines), payload, fmt)


# ---------------------------------------------------------------- 热榜


def render_hot(topics: Sequence[HotTopic], *, channel: str = "httpx", fmt: str = "both") -> str:
    lines = [f"## 贴吧热议榜（{len(topics)} 条）"]
    if not topics:
        lines.append("_热榜为空_")
    for index, topic in enumerate(topics, start=1):
        lines.append(f"{index}. [{clean_text(topic.name, 80)}]({topic.url}) — 讨论 {fmt_num(topic.discuss_num)}")
        if topic.desc:
            lines.append(f"   - {clean_text(topic.desc, 120)}")
    payload = _done(
        "hot",
        channel=channel,
        topics_cols=list(TOPIC_COLS),
        topics=_columns(topics, TOPIC_COLS),
    )
    return _compose("\n".join(lines), payload, fmt)


# ---------------------------------------------------------------- 用户


def render_user(profile: UserProfile, *, fmt: str = "both") -> str:
    lines = [
        f"## {profile.display_name}",
        f"- UID: {profile.user_id} · 用户名: {profile.user_name or '-'} · 等级 {profile.level} · "
        f"{_GENDER.get(profile.gender, '未知')}",
        f"- 发帖 {fmt_num(profile.post_num)} · 主题 {fmt_num(profile.thread_num)} · "
        f"粉丝 {fmt_num(profile.fan_num)} · 关注 {fmt_num(profile.follow_num)} · 吧 {fmt_num(profile.forum_num)}",
        f"- 获赞 {fmt_num(profile.agree_num)}",
    ]
    if profile.ip:
        lines.append(f"- IP 属地: {profile.ip}")
    if profile.sign:
        lines.append(f"- 签名: {clean_text(profile.sign, 200)}")
    if profile.url:
        lines.append(f"- 主页: {profile.url}")
    if profile.threads:
        lines.append("\n### 近期主题帖")
        for index, thread in enumerate(profile.threads, start=1):
            meta = (
                f"{thread.fname or '-'}吧 · 回复 {fmt_num(thread.reply_num)} · "
                f"{fmt_time(thread.create_time)}"
            )
            lines.append(f"{index}. [{clean_text(thread.title, 80)}]({thread.url}) — {meta}")
    else:
        lines.append("\n_没有拿到近期主题帖_")
    if profile.degraded_from:
        lines.append(f"\n> 降级：{profile.degraded_from}")

    user_scalars = as_dict(profile)
    user_scalars.pop("threads", None)  # 单独成表，避免同一份数据在 JSON 里出现两次
    payload: dict[str, Any] = _done(
        "user",
        name=profile.display_name,
        uid=profile.user_id,
        channel=profile.channel,
        user=user_scalars,
        threads_cols=list(USER_THREAD_COLS),
        threads=_columns(profile.threads, USER_THREAD_COLS),
    )
    if profile.degraded_from:
        payload["degraded_from"] = profile.degraded_from
    return _compose("\n".join(lines), payload, fmt)


__all__ = ["render_search", "render_hot", "render_user"]
