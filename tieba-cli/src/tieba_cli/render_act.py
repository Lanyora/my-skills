"""写操作（评论 / 点赞）与凭据导入的渲染。

与只读命令使用同一契约：Markdown + 末尾 ```json 块。
预览必须带 ``preview: true``，成功结果带 pid / 链接。
"""

from __future__ import annotations

import json
from typing import Any

from .render import _compose, _done, clean_text
from .target import thread_url

_CHANNEL_LABEL = {
    "claw": "官方 claw（TB_TOKEN）",
    "bduss": "BDUSS（网页端，任意吧）",
    "missing": "无可用凭据（missing）",
}


def _channel_text(channel: str) -> str:
    return _CHANNEL_LABEL.get(channel, channel)


def _rate_line(rate: dict[str, Any]) -> str:
    return (
        f"每小时 {rate.get('used_last_hour', 0)}/{rate.get('limit_per_hour', '?')} 已用，"
        f"剩余 {rate.get('remaining', '?')}；"
        f"最小间隔 {rate.get('min_interval', '?')}s，"
        f"下次可用 {rate.get('next_allowed_in', 0)}s 后"
    )


def render_comment_preview(
    *, tid: int, title: str, text: str, channel: str, rate: dict[str, Any]
) -> str:
    """``comment`` 命令的预览（不发送写请求）。"""

    lines = [
        "## 评论预览（未发出）",
        f"- 目标: tid={tid}「{clean_text(title, 60) or '标题未知'}」",
        f"- 通道: {_channel_text(channel)}",
        f"- 内容（{len(text)} 字符）: {clean_text(text, 200)}",
        f"- 限频: {_rate_line(rate)}",
        "",
        "确认无误后加 `--confirm` 重新执行；无可用凭据时会返回 `CRED_MISSING`。",
    ]
    payload = _done(
        "comment",
        preview=True,
        confirm=False,
        tid=tid,
        title=title,
        text=text,
        channel=channel,
        rate_limit=rate,
        note="仅预览，未发送写请求",
    )
    return _compose("\n".join(lines), payload)


def render_comment_result(
    *,
    tid: int,
    pid: int,
    url: str,
    channel: str,
    text: str = "",
    idempotent: bool = False,
    verified_by: str = "receipt",
) -> str:
    """评论成功的返回（pid + 帖子链接）。"""

    lines = [
        "## 评论已发送" + ("（幂等命中，未重复发送）" if idempotent else ""),
        f"- 帖子: tid={tid}",
        f"- 楼层 pid: {pid or '-'}",
        f"- 链接: {url}",
        f"- 通道: {_channel_text(channel)}",
    ]
    if verified_by == "readback":
        lines.append("- 确认方式: 回执无 pid，**回读楼层定位成功**")
    if text:
        lines.append(f"- 内容: {clean_text(text, 120)}")
    payload = _done(
        "comment",
        tid=tid,
        pid=pid,
        url=url,
        channel=channel,
        idempotent=idempotent,
        verified_by=verified_by,
    )
    return _compose("\n".join(lines), payload)


def render_post_preview(
    *, forum: str, title: str, content: str, channel: str, rate: dict[str, Any]
) -> str:
    """``post`` 命令的预览：新帖会直接挂在吧首，让人看清楚再发。"""

    lines = [
        "## 主题帖预览（未发出）",
        f"- 目标吧: {forum}",
        f"- 标题（{len(title)} 字符）: {clean_text(title, 80)}",
        f"- 正文（{len(content)} 字符）: {clean_text(content, 240)}",
        f"- 通道: {_channel_text(channel)}",
        f"- 限频: {_rate_line(rate)}",
        "",
        "这是**新开主题帖**，发出后会出现在吧首页。确认无误后加 `--confirm` 重新执行。",
    ]
    payload = _done(
        "post",
        preview=True,
        confirm=False,
        forum=forum,
        title=title,
        content=content,
        channel=channel,
        rate_limit=rate,
        note="仅预览，未发送写请求",
    )
    return _compose("\n".join(lines), payload)


def render_post_result(
    *,
    forum: str,
    tid: int,
    pid: int,
    title: str,
    channel: str,
    idempotent: bool = False,
    verified_by: str = "receipt",
) -> str:
    lines = [
        "## 主题帖已发布" + ("（幂等命中，未重复发送）" if idempotent else ""),
        f"- 吧: {forum}",
        f"- 帖子: tid={tid}",
        f"- 标题: {clean_text(title, 80)}",
        f"- 链接: {thread_url(tid)}" if tid else "- 链接: -",
        f"- 通道: {_channel_text(channel)}",
    ]
    if verified_by == "readback":
        lines.append("- 确认方式: 回执无 tid，**回读吧首页定位成功**")
    payload = _done(
        "post",
        forum=forum,
        tid=tid,
        pid=pid,
        title=title,
        url=thread_url(tid) if tid else "",
        channel=channel,
        idempotent=idempotent,
        verified_by=verified_by,
    )
    return _compose("\n".join(lines), payload)


def render_like_preview(*, tid: int, title: str, op: str, channel: str, rate: dict[str, Any]) -> str:
    """``like`` 命令的预览。"""

    action = "点赞" if op == "like" else "取消点赞"
    lines = [
        f"## 点赞预览（未发出）：{action}",
        f"- 目标: tid={tid}「{clean_text(title, 60) or '标题未知'}」",
        f"- 通道: {_channel_text(channel)}",
        f"- 参数: obj_type=3（主帖）, op_type={'0' if op == 'like' else '1'}",
        f"- 限频: {_rate_line(rate)}",
        "",
        "确认无误后加 `--confirm` 重新执行；无可用凭据时会返回 `CRED_MISSING`。",
    ]
    payload = _done(
        "like",
        preview=True,
        confirm=False,
        tid=tid,
        title=title,
        op=op,
        channel=channel,
        rate_limit=rate,
        note="仅预览，未发送写请求",
    )
    return _compose("\n".join(lines), payload)


def render_like_result(*, tid: int, op: str, status: str, channel: str, idempotent: bool = False) -> str:
    lines = [
        "## 点赞操作已完成" + ("（幂等命中，未重复发送）" if idempotent else ""),
        f"- 帖子: tid={tid}",
        f"- 结果: {status}（op={op}）",
        f"- 通道: {_channel_text(channel)}",
    ]
    payload = _done(
        "like",
        tid=tid,
        op=op,
        status=status,
        channel=channel,
        idempotent=idempotent,
    )
    return _compose("\n".join(lines), payload)


def render_favorite_result(
    *,
    tid: int,
    title: str,
    pid: int,
    op: str,
    channel: str,
    preview: bool,
    rate: dict[str, Any] | None = None,
) -> str:
    """收藏 / 取消收藏。"""

    action = "收藏" if op == "collect" else "取消收藏"
    if preview:
        lines = [
            f"## {action}预览（未执行）",
            f"- 目标: tid={tid}「{clean_text(title, 60) or '标题未知'}」",
            f"- 主楼 pid: {pid}",
            f"- 通道: {_channel_text(channel)}",
            f"- 限频: {_rate_line(rate or {})}",
            "",
            "确认无误后加 `--confirm` 重新执行。",
        ]
        payload = _done(
            "favorite", preview=True, confirm=False, tid=tid, title=title,
            pid=pid, op=op, channel=channel, rate_limit=rate or {},
            note="仅预览，未发送写请求",
        )
        return _compose("\n".join(lines), payload)

    lines = [
        f"## 已{action}",
        f"- 帖子: tid={tid}「{clean_text(title, 60) or '-'}」",
        f"- 通道: {_channel_text(channel)}",
        "- 说明: 贴吧没有可读的收藏状态接口，这里只认服务端回执（`error_code=0`）；"
        "最终以 App / 网页里看到的为准。",
    ]
    payload = _done(
        "favorite", tid=tid, title=title, pid=pid, op=op, channel=channel,
        requested=True,
    )
    return _compose("\n".join(lines), payload)


def render_follow_result(
    *,
    forum: str,
    op: str,
    channel: str,
    preview: bool,
    verified: bool = False,
    total: int = 0,
    rate: dict[str, Any] | None = None,
) -> str:
    """关注 / 取关吧；关注状态能回读，所以报 verified。"""

    action = "关注" if op == "follow" else "取关"
    if preview:
        lines = [
            f"## {action}预览（未执行）",
            f"- 目标吧: {forum}",
            f"- 通道: {_channel_text(channel)}",
            f"- 限频: {_rate_line(rate or {})}",
            "",
            "确认无误后加 `--confirm` 重新执行。",
        ]
        payload = _done(
            "follow", preview=True, confirm=False, forum=forum, op=op,
            channel=channel, rate_limit=rate or {},
            note="仅预览，未发送写请求",
        )
        return _compose("\n".join(lines), payload)

    lines = [
        f"## 已{action}" if verified else f"## {action}请求已提交（回读未确认）",
        f"- 吧: {forum}",
        f"- 回读确认: {'状态已生效' if verified else '暂未确认'}（当前共关注 {total} 个吧）",
        f"- 通道: {_channel_text(channel)}",
    ]
    payload = _done(
        "follow", forum=forum, op=op, channel=channel, verified=verified, total=total,
    )
    return _compose("\n".join(lines), payload)


def render_sign_result(
    *,
    forum: str,
    channel: str,
    preview: bool,
    signed: bool = False,
    already: bool = False,
    bonus: int = 0,
    days: int = 0,
    rate: dict[str, Any] | None = None,
) -> str:
    """吧签到：预览 / 成功 / 今天已签 三种形态。"""

    if preview:
        lines = [
            "## 签到预览（未签到）",
            f"- 目标吧: {forum}",
            f"- 通道: {_channel_text(channel)}",
            f"- 限频: {_rate_line(rate or {})}",
            "",
            "确认无误后加 `--confirm` 重新执行。签到一天一次，重复签到不算失败。",
        ]
        payload = _done(
            "sign",
            preview=True,
            confirm=False,
            forum=forum,
            channel=channel,
            rate_limit=rate or {},
            note="仅预览，未发送写请求",
        )
        return _compose("\n".join(lines), payload)

    if already:
        head = "## 今天已经签过了"
    elif signed:
        head = "## 签到成功"
    else:
        head = "## 签到完成（服务端未返回加分）"

    lines = [head, f"- 吧: {forum}", f"- 加分: {bonus}"]
    if days:
        lines.append(f"- 累计签到: {days} 天")
    lines.append(f"- 通道: {_channel_text(channel)}")
    payload = _done(
        "sign",
        forum=forum,
        channel=channel,
        signed=signed,
        already=already,
        bonus=bonus,
        days=days,
    )
    return _compose("\n".join(lines), payload)


def render_delete_preview(
    *,
    tid: int,
    kind: str,
    pid: int,
    title: str,
    forum: str,
    floor: int,
    author_id: int,
    text: str,
    channel: str,
    rate: dict[str, Any],
) -> str:
    """``delete`` 命令的预览：删帖不可恢复，必须让人看清再点头。"""

    what = "整条主题帖" if kind == "thread" else f"第 {floor} 楼"
    lines = [
        "## 删除预览（未删除）",
        f"- 目标: {what}",
        f"- 帖子: tid={tid}「{clean_text(title, 60) or '标题未知'}」" + (f"（{forum}吧）" if forum else ""),
        f"- 作者 uid: {author_id}",
        f"- 内容: {clean_text(text, 160)}",
        f"- 通道: {_channel_text(channel)}",
        f"- 限频: {_rate_line(rate)}",
        "",
        "**删除不可恢复，且本版本只允许删自己发的内容。**",
        "确认无误后加 `--confirm` 重新执行。",
    ]
    payload = _done(
        "delete",
        preview=True,
        confirm=False,
        tid=tid,
        kind=kind,
        pid=pid,
        title=title,
        forum=forum,
        floor=floor,
        author_id=author_id,
        channel=channel,
        rate_limit=rate,
        note="仅预览，未发送写请求",
    )
    return _compose("\n".join(lines), payload)


def render_delete_result(
    *,
    tid: int,
    kind: str,
    pid: int,
    title: str,
    forum: str,
    floor: int,
    channel: str,
    verified: bool,
) -> str:
    what = "主题帖" if kind == "thread" else f"第 {floor} 楼"
    lines = [
        "## 已删除" if verified else "## 删除请求已提交（回读未确认）",
        f"- 目标: {what}",
        f"- 帖子: tid={tid}「{clean_text(title, 60) or '-'}」" + (f"（{forum}吧）" if forum else ""),
        f"- 通道: {_channel_text(channel)}",
        f"- 回读确认: {'已确认消失' if verified else '暂未确认，稍后自己刷新看看'}",
    ]
    payload = _done(
        "delete",
        tid=tid,
        kind=kind,
        pid=pid,
        title=title,
        forum=forum,
        floor=floor,
        channel=channel,
        deleted=verified,
        verified=verified,
    )
    return _compose("\n".join(lines), payload)


def render_auth_import(status: dict[str, Any], *, imported: list[str]) -> str:
    """``auth import`` 的结果：只展示打码摘要。"""

    channels = status.get("channels") or {}
    lines = [
        "## 凭据已导入",
        f"- 写入字段: {', '.join(imported) if imported else '（无变化）'}",
        f"- claw: {channels.get('claw', 'missing')}",
        f"- bduss: {channels.get('bduss', 'missing')}",
        f"- 凭据文件: {status.get('credentials_path', '-')}",
        f"- 摘要: {json.dumps(status.get('masked') or {}, ensure_ascii=False)}",
    ]
    payload = _done(
        "auth",
        action="import",
        imported=imported,
        channels=channels,
        credentials_path=status.get("credentials_path"),
        masked=status.get("masked") or {},
    )
    return _compose("\n".join(lines), payload)


__all__ = [
    "render_favorite_result",
    "render_follow_result",
    "render_sign_result",
    "render_delete_preview",
    "render_delete_result",
    "render_comment_preview",
    "render_comment_result",
    "render_like_preview",
    "render_like_result",
    "render_auth_import",
]
