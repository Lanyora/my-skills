"""视频端点：一端点一函数。"""

from __future__ import annotations

from typing import Any

from ..kernel.errors import BiliError, invalid_input, not_found, not_logged_in
from ..kernel.ids import is_bvid, to_id
from ..transport import Policy, Transport
from ..transport.creds import CredentialStore
from . import _sdk
from .models import (
    AiSummary,
    ChapterSet,
    CommentPage,
    CommentThread,
    Danmaku,
    FrameSet,
    RelatedVideo,
    Subtitle,
    SubtitleTrack,
    Video,
    normalize_ai,
    normalize_chapters,
    normalize_comment_page,
    normalize_comment_thread,
    normalize_danmaku,
    normalize_related,
    normalize_storyboard,
    normalize_subtitle_body,
    normalize_subtitle_tracks,
    normalize_video,
    strict_int,
)

INFO_TTL = 86400  # 静态元信息缓存 24h
FRAMES_TTL = 86400  # 故事板按 cid 生成，静态；与 video.info 同 TTL
THREAD_TTL = 120  # 楼中楼会增删，与 video.comments 同 TTL
CHAPTERS_TTL = 3600  # UP 可改章节，1h 足够
THREAD_PAGE_SIZE = 20  # 上游硬上限：ps>20 静默回 20
THREAD_MAX_PAGES = 5  # 整树最多 5 页（100 条），给 L3 用
LANG_PRIORITY = ("zh-Hans", "zh-CN", "ai-zh", "zh", "en")


def _transport(transport: Transport | None) -> Transport:
    if transport is not None:
        return transport
    from .. import runtime

    return runtime.get().transport


def _check_bvid(bvid: str) -> str:
    text = bvid.strip()
    if not is_bvid(text):
        raise invalid_input(f"不是合法的 BV 号：{bvid}", next="传 BV1xxxxxxxxx 形式")
    return text


def _bool_of(value: Any) -> bool | None:
    """把 0/1、true/false、"0"/"1"、"true"/"false" 归一成 bool；认不出返回 None。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("0", "false"):
            return False
        if text in ("1", "true"):
            return True
    return None


def _flag(raw: Any, *keys: str) -> bool:
    """把回读接口的返回值归一成 bool：可能是 0/1，也可能包一层 {"like": 1}。

    认不出的结构/值抛 upstream_error（由写后核验记成「回读失败，无法确认」），
    不能默认 False：unlike/unfollow 会把「读不到」误判成「已取消」；
    也不能只看真假值：字符串 "0" 是 Truthy，会把 like 误判成已点赞。
    """
    if isinstance(raw, dict):
        for key in keys:
            if key in raw:
                flag = _bool_of(raw[key])
                if flag is None:
                    raise BiliError(
                        "upstream_error",
                        f"回读接口的 {key} 不是可解析的布尔值：{raw[key]!r}",
                        next="可能是 SDK 或接口变更；本次写操作需要人工核对",
                    )
                return flag
        raise BiliError(
            "upstream_error",
            f"回读接口返回结构异常，读不到 {'/'.join(keys)} 字段",
            next="可能是 SDK 或接口变更；本次写操作需要人工核对",
        )
    if raw is None:
        raise BiliError(
            "upstream_error",
            "回读接口没有返回数据",
            next="可能是 SDK 或接口变更；本次写操作需要人工核对",
        )
    flag = _bool_of(raw)
    if flag is None:
        raise BiliError(
            "upstream_error",
            f"回读接口返回的不是可解析的布尔值：{raw!r}",
            next="可能是 SDK 或接口变更；本次写操作需要人工核对",
        )
    return flag


def _strict_int(value: Any, field: str) -> int:
    try:
        return strict_int(value, field)
    except ValueError as exc:
        raise BiliError(
            "upstream_error", f"回读接口的 {exc}", next="可能是 SDK 或接口变更；本次写操作需要人工核对"
        ) from exc


def _check_page(page: int) -> int:
    if page < 1:
        raise invalid_input(f"page 必须从 1 开始，收到 {page}", next="分P 从 1 计数")
    if page > 10000:
        raise invalid_input(f"page 过大：{page}", next="分P 不可能超过 10000")
    return page


def _pick_track(tracks: list[SubtitleTrack], lang: str | None) -> SubtitleTrack:
    if lang:
        for t in tracks:
            if t.lan.lower() == lang.lower():
                return t
        for t in tracks:
            if t.lan.lower().startswith(lang.lower()):
                return t
    for want in LANG_PRIORITY:
        for t in tracks:
            if t.lan.lower() == want.lower():
                return t
    return tracks[0]


async def info(bvid: str, *, page: int = 1, transport: Transport | None = None) -> Video:
    """视频元信息。"""
    bvid = bvid.strip()
    if not is_bvid(bvid):
        raise invalid_input(f"不是合法的 BV 号：{bvid}", next="传 BV1xxxxxxxxx 形式")
    _check_page(page)

    t = _transport(transport)
    aid = _sdk.to_aid(bvid)
    raw = await t.call(
        Policy("video.info", ttl=INFO_TTL, retries=1),
        lambda: _sdk.fetch_video_info(bvid),
        cache_key=f"video.info:{bvid}",
    )
    model = normalize_video(raw, bvid=bvid, aid=aid, page=page)
    if page > len(model.pages):
        raise invalid_input(
            f"该视频只有 {len(model.pages)} 个分P，请求的是第 {page} 个",
            next=f"page 取 1–{len(model.pages)}",
        )
    return model


async def subtitle(
    bvid: str, *, page: int = 1, lang: str | None = None, transport: Transport | None = None
) -> Subtitle:
    """字幕：返回全部轨道 + 选中语言的段落。需要登录。"""
    model = await info(bvid, page=page, transport=transport)
    t = _transport(transport)
    raw = await t.call(
        Policy("video.subtitle", retries=1),
        lambda: _sdk.fetch_subtitle_tracks(bvid, model.cid),
    )
    tracks = normalize_subtitle_tracks(raw)
    if not tracks:
        if not CredentialStore().is_logged_in():
            raise not_logged_in(next="字幕接口需要登录；先登录，或跳过字幕改看 AI 总结/弹幕")
        raise not_found("该视频没有字幕", next="可以改看 AI 总结或弹幕")
    track = _pick_track(tracks, lang)
    body = await t.call(
        Policy("video.subtitle.body", ttl=3600, retries=1, timeout=t.timeout),
        lambda: _sdk.fetch_subtitle_json(track.url, t.timeout),
        cache_key=f"video.subtitle.body:{bvid}:{model.cid}:{track.lan}",
    )
    return Subtitle(tracks=tracks, lang=track.lan, segments=normalize_subtitle_body(body))


async def danmaku(bvid: str, *, page: int = 1, transport: Transport | None = None) -> list[Danmaku]:
    """弹幕：该分P 的全量弹幕（SDK 按 6 分钟分段，传 cid 时忽略 page_index）。"""
    model = await info(bvid, page=page, transport=transport)
    t = _transport(transport)
    raw = await t.call(
        Policy("video.danmaku", retries=1),
        lambda: _sdk.fetch_danmaku(bvid, model.cid),
    )
    return normalize_danmaku(raw)


async def comments(
    bvid: str, *, page: int = 1, sort: str = "hot", transport: Transport | None = None
) -> CommentPage:
    """评论：一级评论，按热度或时间。page 只表示评论页码，与分P 无关。"""
    if sort not in ("hot", "time"):
        raise invalid_input(f"sort 只能是 hot/time，收到 {sort}")
    bvid = bvid.strip()
    if not is_bvid(bvid):
        raise invalid_input(f"不是合法的 BV 号：{bvid}", next="传 BV1xxxxxxxxx 形式")
    if page < 1:
        raise invalid_input(f"page 从 1 开始，收到 {page}")

    aid = _sdk.to_aid(bvid)
    t = _transport(transport)
    raw = await t.call(
        Policy("video.comments", ttl=120, retries=1),
        lambda: _sdk.fetch_comments(aid, page, sort),
        cache_key=f"video.comments:{aid}:{page}:{sort}",
    )
    return normalize_comment_page(raw, oid=aid, page=page, sort=sort)


async def related(bvid: str, *, transport: Transport | None = None) -> list[RelatedVideo]:
    """相关推荐。"""
    bvid = bvid.strip()
    if not is_bvid(bvid):
        raise invalid_input(f"不是合法的 BV 号：{bvid}", next="传 BV1xxxxxxxxx 形式")
    t = _transport(transport)
    raw = await t.call(
        Policy("video.related", ttl=3600, retries=1),
        lambda: _sdk.fetch_related(bvid),
        cache_key=f"video.related:{bvid}",
    )
    items = raw if isinstance(raw, list) else (raw.get("data") or [])
    return normalize_related(items)


async def ai(bvid: str, *, page: int = 1, transport: Transport | None = None) -> AiSummary:
    """站内 AI 总结。需要登录。"""
    model = await info(bvid, page=page, transport=transport)
    t = _transport(transport)
    raw = await t.call(
        Policy("video.ai", ttl=3600, retries=1),
        lambda: _sdk.fetch_ai(bvid, model.cid),
        cache_key=f"video.ai:{bvid}:{model.cid}",
    )
    return normalize_ai(raw)


# ---------- 内容深度（M7）：故事板 / 章节 / 楼中楼 ----------


def _check_rpid(rpid: str) -> str:
    """rpid 可能是 19 位（> 2^53），全程字符串；只在 _sdk 边界转一次 int。"""
    try:
        text = to_id(rpid)
    except (TypeError, ValueError):
        raise invalid_input(
            f"rpid 必须是评论 id 数字串，收到 {rpid!r}",
            next="rpid 从 video_comments 的 items[].rpid 原样传，别转数字",
        ) from None
    if not text.isdigit() or int(text) <= 0:
        raise invalid_input(
            f"rpid 必须是评论 id 数字串，收到 {rpid!r}",
            next="rpid 从 video_comments 的 items[].rpid 原样传，别转数字",
        )
    return text


def _clamp_size(size: int) -> int:
    """上游 ps 上限 20，传 30 会静默回 20；这里先 clamp 再回显实际值。"""
    return min(max(int(size), 1), THREAD_PAGE_SIZE)


def _drop_cached(t: Transport, cache_key: str) -> None:
    """删掉刚刚写入的缓存条目。

    降级结果不能按正常数据的 TTL 缓存：故事板可能是暂时没生成（刚投稿/转码中），
    冻结 24h 会让模型一整天只看到「没有故事板」。
    """
    try:
        t.invalidate_prefix(cache_key)
    except Exception:  # 缓存失效失败不影响本次结果
        pass


async def frames(
    bvid: str, *, page: int = 1, transport: Transport | None = None
) -> FrameSet:
    """视频封面 + 故事板。storyboard 缺失时降级为 cover-only，不抛错。"""
    bvid = _check_bvid(bvid)
    model = await info(bvid, page=page, transport=transport)
    t = _transport(transport)
    cache_key = f"video.frames:{bvid}:{model.cid}"
    raw = await t.call(
        Policy("video.frames", ttl=FRAMES_TTL, retries=1),
        lambda: _sdk.fetch_storyboard(bvid, model.cid, t.timeout),
        cache_key=cache_key,
    )
    fs = normalize_storyboard(
        raw,
        bvid=bvid,
        cid=model.cid,
        page=model.page,
        cover=model.pic,
        duration=model.duration,
    )
    if fs.storyboard_missing:
        # 10008 / 空 data 是「这次没有」，不是「永远没有」：立即失效，
        # 让下一次调用重新问上游（真·永久缺失的代价只是每次多一次 GET）。
        _drop_cached(t, cache_key)
    return fs


async def chapters(
    bvid: str, *, page: int = 1, transport: Transport | None = None
) -> ChapterSet:
    """章节/时间轴。无章节时返回空列表（不是错误）。不需要登录。"""
    bvid = _check_bvid(bvid)
    model = await info(bvid, page=page, transport=transport)
    t = _transport(transport)
    raw = await t.call(
        Policy("video.chapters", ttl=CHAPTERS_TTL, retries=1),
        lambda: _sdk.fetch_view_points(bvid, model.cid, model.aid, t.timeout),
        cache_key=f"video.chapters:{bvid}:{model.cid}",
    )
    return normalize_chapters(
        raw,
        bvid=bvid,
        cid=model.cid,
        page=model.page,
        duration=model.duration,
        parts=model.pages,
    )


async def comment_thread(
    bvid: str,
    rpid: str,
    *,
    page: int = 1,
    size: int = THREAD_PAGE_SIZE,
    transport: Transport | None = None,
) -> CommentThread:
    """指定根 rpid 下的子评论（单页）。按时间升序，无 sort 参数。不需要登录。

    注意：上游对「树内任意子评论的 rpid」都会返回整棵树（不报错），所以
    rpid 必须是根评论 id；否则 root 会指向错误的「楼主」。
    """
    bvid = _check_bvid(bvid)
    rpid = _check_rpid(rpid)
    _check_page(page)
    size = _clamp_size(size)

    aid = _sdk.to_aid(bvid)
    t = _transport(transport)
    try:
        raw = await t.call(
            Policy("video.comment_thread", ttl=THREAD_TTL, retries=1),
            lambda: _sdk.fetch_sub_replies(aid, rpid, page, size, t.timeout),
            cache_key=f"video.comment_thread:{aid}:{rpid}:{page}:{size}",
        )
    except BiliError as exc:
        upstream = exc.detail.get("upstream_code")
        if upstream == 12006:
            # 根评论不存在/已删除：from_exception 只会给 upstream_error，语义太弱
            raise not_found(
                "该评论不存在或已删除",
                next="用 video_comments 重新找 rpid；楼中楼可能被删除或折叠",
            ) from exc
        if upstream == 12002:
            raise BiliError(
                "upstream_error", "评论区已关闭", next="该视频不接受评论"
            ) from exc
        raise
    return normalize_comment_thread(raw, oid=aid, rpid=rpid, page=page, size=size)


# ---------- 写后回读（write.verify_after_write） ----------
# 只服务写后核验：Policy 按读计量，cache_key=None 强制回源——拿旧缓存下结论等于没核验。
# SDK 调用一律走 _sdk 的公开封装，endpoints 层不直接 import bilibili_api。


async def has_liked(bvid: str, *, transport: Transport | None = None) -> bool:
    """当前账号是否已点赞该视频（回读核验，不缓存）。"""
    bvid = _check_bvid(bvid)
    t = _transport(transport)
    raw = await t.call(
        Policy("video.has_liked", retries=1),
        lambda: _sdk.fetch_liked(bvid),
    )
    return _flag(raw, "like")


async def pay_coins(bvid: str, *, transport: Transport | None = None) -> int:
    """当前账号已为该视频投入的硬币数（回读核验，不缓存）。"""
    bvid = _check_bvid(bvid)
    t = _transport(transport)
    raw = await t.call(
        Policy("video.pay_coins", retries=1),
        lambda: _sdk.fetch_pay_coins(bvid),
    )
    return _strict_int(raw, "pay_coins")


async def has_favoured(bvid: str, *, transport: Transport | None = None) -> bool:
    """当前账号是否已收藏该视频（回读核验，不缓存）。"""
    bvid = _check_bvid(bvid)
    t = _transport(transport)
    raw = await t.call(
        Policy("video.has_favoured", retries=1),
        lambda: _sdk.fetch_favoured(bvid),
    )
    return _flag(raw, "favoured")
