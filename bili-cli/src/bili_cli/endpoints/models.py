"""领域模型：L2 的出口，L3/L4 只见模型不见 raw。"""

from __future__ import annotations

import json

import html
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from ..kernel.ids import to_id

_TAG_RE = re.compile(r"<[^>]+>")


def strip_html(text: object) -> str:
    if not isinstance(text, str):
        return ""
    return html.unescape(_TAG_RE.sub("", text)).strip()


def as_int(value: object, default: int = 0) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Owner:
    mid: str
    name: str


@dataclass(frozen=True)
class Stat:
    view: int = 0
    danmaku: int = 0
    reply: int = 0
    like: int = 0
    coin: int = 0
    favorite: int = 0
    share: int = 0


@dataclass(frozen=True)
class Page:
    cid: str
    page: int
    part: str
    duration: int


@dataclass(frozen=True)
class Video:
    bvid: str
    aid: str
    cid: str
    title: str
    desc: str
    duration: int
    pubdate: int
    pic: str
    tname: str
    owner: Owner
    stat: Stat
    pages: list[Page] = field(default_factory=list)
    page: int = 1

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return data


def normalize_video(raw: dict[str, Any], *, bvid: str, aid: str, page: int = 1) -> Video:
    """raw 是上游原样返回；这里只做归一，不裁剪、不拼文案。"""
    pages_raw = raw.get("pages") or []
    pages = [
        Page(
            cid=to_id(p.get("cid")),
            page=as_int(p.get("page"), i + 1),
            part=str(p.get("part") or ""),
            duration=as_int(p.get("duration")),
        )
        for i, p in enumerate(pages_raw)
    ]
    duration = as_int(raw.get("duration"))
    if not pages:
        # 单 P 视频 pages 可能为空：合成一页，避免上层 IndexError
        pages = [Page(cid=to_id(raw.get("cid")), page=1, part="", duration=duration)]

    idx = max(page, 1) - 1
    current = pages[min(idx, len(pages) - 1)]
    owner_raw = raw.get("owner") or {}
    stat_raw = raw.get("stat") or {}

    return Video(
        bvid=bvid,
        aid=to_id(aid or raw.get("aid")),
        cid=current.cid or to_id(raw.get("cid")),
        title=strip_html(raw.get("title")),
        desc=strip_html(raw.get("desc")),
        duration=duration,
        pubdate=as_int(raw.get("pubdate")),
        pic=str(raw.get("pic") or ""),
        tname=str(raw.get("tname") or ""),
        owner=Owner(mid=to_id(owner_raw.get("mid")), name=str(owner_raw.get("name") or "")),
        stat=Stat(
            view=as_int(stat_raw.get("view")),
            danmaku=as_int(stat_raw.get("danmaku")),
            reply=as_int(stat_raw.get("reply")),
            like=as_int(stat_raw.get("like")),
            coin=as_int(stat_raw.get("coin")),
            favorite=as_int(stat_raw.get("favorite")),
            share=as_int(stat_raw.get("share")),
        ),
        pages=pages,
        page=current.page,
    )


# ---------- 字幕 / 弹幕 / 评论 ----------


@dataclass(frozen=True)
class SubtitleSeg:
    from_s: float
    to_s: float
    text: str

    def to_dict(self):
        return {"from": self.from_s, "to": self.to_s, "text": self.text}


@dataclass(frozen=True)
class SubtitleTrack:
    lan: str
    lan_doc: str
    url: str


@dataclass(frozen=True)
class Subtitle:
    tracks: list[SubtitleTrack]
    lang: str
    segments: list[SubtitleSeg]


@dataclass(frozen=True)
class Danmaku:
    t: float
    text: str
    mode: int
    color: str


@dataclass(frozen=True)
class Comment:
    rpid: str
    oid: str
    root: str
    parent: str
    mid: str
    name: str
    text: str
    like: int
    replies: int
    ctime: int


@dataclass(frozen=True)
class CommentPage:
    oid: str
    page: int
    total: int
    sort: str
    items: list[Comment]
    has_more: bool


@dataclass(frozen=True)
class AiSummary:
    summary: str
    outline: list[str]
    result_type: str = ""


# ---------- 相关推荐 / 用户 ----------


@dataclass(frozen=True)
class RelatedVideo:
    bvid: str
    title: str
    owner_mid: str
    owner_name: str
    view: int
    danmaku: int
    duration: int
    pubdate: int


@dataclass(frozen=True)
class UserProfile:
    mid: str
    name: str
    level: int
    sign: str
    follower: int
    following: int
    official: str
    vip: bool


@dataclass(frozen=True)
class UserVideo:
    bvid: str
    title: str
    view: int
    danmaku: int
    duration: int
    pubdate: int


@dataclass(frozen=True)
class UserVideoPage:
    items: list[UserVideo]
    page: int
    total: int


# ---------- 发现 ----------


@dataclass(frozen=True)
class SearchItem:
    bvid: str
    title: str
    author: str
    mid: str
    play: int
    duration_text: str
    duration: int
    pubdate: int
    description: str


@dataclass(frozen=True)
class HotItem:
    bvid: str
    title: str
    owner_mid: str
    owner_name: str
    view: int
    danmaku: int
    duration: int


@dataclass(frozen=True)
class RankItem:
    bvid: str
    title: str
    owner_name: str
    view: int
    danmaku: int
    duration: int


# ---------- 我的 ----------


@dataclass(frozen=True)
class FavoriteFolder:
    media_id: str
    title: str
    count: int
    fav_state: int = 0


@dataclass(frozen=True)
class FavItem:
    bvid: str
    title: str
    upper: str
    view: int
    duration: int
    fav_time: int
    intro: str = ""
    pubtime: int = 0


@dataclass(frozen=True)
class HistoryItem:
    bvid: str
    title: str
    author: str
    view_at: int
    progress: int
    duration: int


def parse_duration(text: object) -> int:
    """把 "12:34" / "2398:14" / 230 统一成秒。"""
    if isinstance(text, (int, float)):
        return int(text)
    if not isinstance(text, str):
        return 0
    parts = [p for p in text.strip().split(":") if p != ""]
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return 0
    seconds = 0
    for n in nums:
        seconds = seconds * 60 + n
    return seconds


def _owner(raw: object) -> tuple[str, str]:
    if not isinstance(raw, dict):
        return "", ""
    return to_id(raw.get("mid")), str(raw.get("name") or "")


def normalize_subtitle_tracks(raw: dict[str, Any]) -> list[SubtitleTrack]:
    return [
        SubtitleTrack(
            lan=str(t.get("lan") or ""),
            lan_doc=str(t.get("lan_doc") or ""),
            url=str(t.get("subtitle_url") or ""),
        )
        for t in (raw.get("subtitles") or [])
    ]


def normalize_subtitle_body(raw: dict[str, Any]) -> list[SubtitleSeg]:
    return [
        SubtitleSeg(
            from_s=float(item.get("from") or 0.0),
            to_s=float(item.get("to") or 0.0),
            text=str(item.get("content") or ""),
        )
        for item in (raw.get("body") or [])
    ]


def normalize_danmaku(items: list[Any]) -> list[Danmaku]:
    out: list[Danmaku] = []
    for d in items:
        color = str(getattr(d, "color", "") or "")
        if color and not color.startswith("#"):
            color = f"#{color}"
        out.append(
            Danmaku(
                t=float(getattr(d, "dm_time", 0.0) or 0.0),
                text=str(getattr(d, "text", "") or ""),
                mode=as_int(getattr(d, "mode", 0)),
                color=color,
            )
        )
    return out


def normalize_comment(item: dict[str, Any]) -> Comment:
    member = item.get("member") if isinstance(item.get("member"), dict) else {}
    content = item.get("content") if isinstance(item.get("content"), dict) else {}
    return Comment(
        rpid=to_id(item.get("rpid_str") or item.get("rpid")),
        oid=to_id(item.get("oid")),
        root=to_id(item.get("root")),
        parent=to_id(item.get("parent")),
        mid=to_id(member.get("mid")),
        name=str(member.get("uname") or ""),
        text=str(content.get("message") or ""),
        like=as_int(item.get("like")),
        replies=as_int(item.get("rcount")),
        ctime=as_int(item.get("ctime")),
    )


def normalize_comment_page(raw: dict[str, Any], *, oid: str, page: int, sort: str) -> CommentPage:
    items = [normalize_comment(x) for x in (raw.get("replies") or []) if isinstance(x, dict)]
    meta = raw.get("page") if isinstance(raw.get("page"), dict) else {}
    total = as_int(meta.get("count"))
    size = as_int(meta.get("size")) or 20
    return CommentPage(
        oid=to_id(oid),
        page=page,
        total=total,
        sort=sort,
        items=items,
        has_more=(page * size < total),
    )


def normalize_ai(raw: dict[str, Any]) -> AiSummary:
    data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
    model = data.get("model_result") if isinstance(data.get("model_result"), dict) else {}
    outline_raw = model.get("outline") or []
    outline = [
        str(o.get("title") if isinstance(o, dict) else o)
        for o in outline_raw
        if o
    ]
    return AiSummary(
        summary=str(model.get("summary") or data.get("summary") or ""),
        outline=outline,
        result_type=str(model.get("result_type") or data.get("result_type") or ""),
    )


# ---------- 故事板 / 章节 / 楼中楼（M7） ----------


def _abs_url(value: object) -> str:
    """把协议相对/明文 http 的图片 URL 升成 https；空值 → 空串。

    `//x/y.jpg` → `https://x/y.jpg`；`http://x/y.jpg` → `https://x/y.jpg`
    （i0.hdslb.com 支持 https；明文 http 会被 https 客户端的混合内容策略拦掉）。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    if text.startswith("//"):
        return "https:" + text
    if text.startswith("http://"):
        return "https://" + text[len("http://"):]
    return text


@dataclass(frozen=True)
class FrameGrid:
    """一张 sprite 的格子布局：x_len 列 × y_len 行，每格 tile_w × tile_h。"""

    x_len: int = 0
    y_len: int = 0
    tile_w: int = 0
    tile_h: int = 0

    @property
    def tiles(self) -> int:
        return self.x_len * self.y_len


@dataclass(frozen=True)
class FrameSet:
    bvid: str
    cid: str
    page: int
    duration: int
    cover: str                  # video.info 的 pic，已升 https
    sprites: list[str]          # 已补 https 的绝对 URL；缺失时 []
    grid: FrameGrid             # 缺失时全 0
    times: list[int]            # = index 原样，不做任何推算
    pvdata: str = ""            # 只记录、不渲染（排障用）
    storyboard_missing: bool = False  # True = 只有封面


@dataclass(frozen=True)
class Chapter:
    from_s: int
    to_s: int
    content: str
    img: str = ""
    type: int = 0

    def to_dict(self) -> dict[str, Any]:
        # 与 SubtitleSeg 一致：对外只暴露 from/to
        return {"from": self.from_s, "to": self.to_s, "content": self.content}


@dataclass(frozen=True)
class ChapterSet:
    bvid: str
    cid: str
    page: int
    duration: int
    chapters: list[Chapter]
    parts: list[Page]           # 同一次 info 顺带回答「章节 vs 分P」

    @property
    def has_chapters(self) -> bool:
        return bool(self.chapters)


@dataclass(frozen=True)
class CommentThread:
    oid: str                    # aid
    root_rpid: str              # 请求的根
    page: int
    size: int
    total: int                  # page.count
    has_more: bool              # page*size < total
    root: Comment | None        # 顶层 root 归一；缺失为 None
    items: list[Comment]        # 复用现有 Comment
    read_only: bool = False     # config.read_only


def normalize_storyboard(
    raw: object, *, bvid: str, cid: str, page: int, cover: str, duration: int
) -> FrameSet:
    """videoshot 的 data → FrameSet。storyboard 缺失时降级为 cover-only，不抛错。"""
    data = raw if isinstance(raw, dict) else {}
    sprites = [_abs_url(u) for u in (data.get("image") or [])]
    sprites = [u for u in sprites if u]

    # index 是每帧秒数：只保留非负整数，绝不按 i*interval 推
    times: list[int] = []
    for item in data.get("index") or []:
        seconds = as_int(item, -1)
        if seconds >= 0:
            times.append(seconds)

    grid = FrameGrid(
        x_len=as_int(data.get("img_x_len")),
        y_len=as_int(data.get("img_y_len")),
        tile_w=as_int(data.get("img_x_size")),
        tile_h=as_int(data.get("img_y_size")),
    )
    missing = not sprites or not times or not (grid.x_len and grid.y_len and grid.tile_w and grid.tile_h)
    if missing:
        return FrameSet(
            bvid=bvid,
            cid=cid,
            page=page,
            duration=duration,
            cover=_abs_url(cover),
            sprites=[],
            grid=FrameGrid(0, 0, 0, 0),
            times=[],
            pvdata=str(data.get("pvdata") or ""),
            storyboard_missing=True,
        )

    # 防御：sprite 张数不足时，帧下标会指向不存在的图片（如 250 帧只有 2 张图）。
    # 截到容量上限，保证 i//tiles 永远落在 len(sprites)-1 之内。
    capacity = len(sprites) * grid.tiles
    if len(times) > capacity:
        times = times[:capacity]

    return FrameSet(
        bvid=bvid,
        cid=cid,
        page=page,
        duration=duration,
        cover=_abs_url(cover),
        sprites=sprites,
        grid=grid,
        times=times,
        pvdata=str(data.get("pvdata") or ""),
    )


def normalize_chapters(
    raw: object, *, bvid: str, cid: str, page: int, duration: int, parts: list[Page]
) -> ChapterSet:
    """player/v2 的 view_points → ChapterSet。无章节是常态，不抛错。"""
    data = raw if isinstance(raw, dict) else {}
    chapters: list[Chapter] = []
    for item in data.get("view_points") or []:
        if not isinstance(item, dict):
            continue
        from_s = as_int(item.get("from"))
        to_s = as_int(item.get("to"))
        if to_s < from_s:  # 脏数据防御：实测未见
            continue
        chapters.append(
            Chapter(
                from_s=from_s,
                to_s=to_s,
                content=str(item.get("content") or ""),
                img=_abs_url(item.get("imgUrl")),
                type=as_int(item.get("type")),
            )
        )
    return ChapterSet(
        bvid=bvid, cid=cid, page=page, duration=duration, chapters=chapters, parts=parts
    )


def normalize_comment_thread(
    raw: object, *, oid: str, rpid: str, page: int, size: int
) -> CommentThread:
    """reply/reply 的一页 → CommentThread。

    `replies` 越界页是 null 而不是 []（实测 pn=17/99），所以必须 `or []`。
    """
    data = raw if isinstance(raw, dict) else {}
    items = [
        normalize_comment(x) for x in (data.get("replies") or []) if isinstance(x, dict)
    ]
    root_raw = data.get("root")
    root = normalize_comment(root_raw) if isinstance(root_raw, dict) else None
    meta = data.get("page") if isinstance(data.get("page"), dict) else {}
    total = as_int(meta.get("count"))
    config = data.get("config") if isinstance(data.get("config"), dict) else {}
    return CommentThread(
        oid=to_id(oid),
        root_rpid=to_id(rpid),
        page=page,
        size=size,
        total=total,
        has_more=(page * size < total),
        root=root,
        items=items,
        read_only=bool(config.get("read_only")),
    )


def normalize_related(items: list[dict[str, Any]]) -> list[RelatedVideo]:
    out = []
    for x in items:
        mid, name = _owner(x.get("owner"))
        stat = x.get("stat") if isinstance(x.get("stat"), dict) else {}
        out.append(
            RelatedVideo(
                bvid=str(x.get("bvid") or ""),
                title=strip_html(x.get("title")),
                owner_mid=mid,
                owner_name=name,
                view=as_int(stat.get("view")),
                danmaku=as_int(stat.get("danmaku")),
                duration=parse_duration(x.get("duration")),
                pubdate=as_int(x.get("pubdate")),
            )
        )
    return out


def normalize_user_profile(info: dict[str, Any], relation: dict[str, Any] | None = None) -> UserProfile:
    rel = relation or {}
    official = info.get("official") if isinstance(info.get("official"), dict) else {}
    vip = info.get("vip") if isinstance(info.get("vip"), dict) else {}
    return UserProfile(
        mid=to_id(info.get("mid")),
        name=str(info.get("name") or ""),
        level=as_int(info.get("level")),
        sign=str(info.get("sign") or ""),
        follower=as_int(rel.get("follower")),
        following=as_int(rel.get("following")),
        official=str(official.get("title") or ""),
        vip=bool(vip.get("status")),
    )


def normalize_user_videos(raw: dict[str, Any], *, page: int) -> UserVideoPage:
    # 空间投稿接口的 list 是对象 {slist, tlist, vlist}，不是数组
    block = raw.get("list")
    if isinstance(block, dict):
        entries = block.get("vlist") or block.get("slist") or block.get("tlist") or []
    elif isinstance(block, list):
        entries = block
    else:
        entries = []

    items = []
    for x in entries:
        if not isinstance(x, dict):
            continue
        stat = x.get("stat") if isinstance(x.get("stat"), dict) else {}
        items.append(
            UserVideo(
                bvid=str(x.get("bvid") or ""),
                title=strip_html(x.get("title")),
                view=as_int(stat.get("view", x.get("play"))),
                danmaku=as_int(stat.get("danmaku", x.get("video_review"))),
                duration=parse_duration(x.get("length", x.get("duration"))),
                pubdate=as_int(x.get("created", x.get("pubdate"))),
            )
        )
    total = as_int(((raw.get("page") or {}).get("count")))
    return UserVideoPage(items=items, page=page, total=total)


def normalize_search(raw: dict[str, Any]) -> list[SearchItem]:
    out = []
    for x in raw.get("result") or []:
        if x.get("type") != "video":
            continue
        out.append(
            SearchItem(
                bvid=str(x.get("bvid") or ""),
                title=strip_html(x.get("title")),
                author=str(x.get("author") or ""),
                mid=to_id(x.get("mid")),
                play=as_int(x.get("play")),
                duration_text=str(x.get("duration") or ""),
                duration=parse_duration(x.get("duration")),
                pubdate=as_int(x.get("pubdate")),
                description=strip_html(x.get("description")),
            )
        )
    return out


def normalize_hot(raw: dict[str, Any]) -> list[HotItem]:
    out = []
    for x in raw.get("list") or []:
        mid, name = _owner(x.get("owner"))
        stat = x.get("stat") if isinstance(x.get("stat"), dict) else {}
        out.append(
            HotItem(
                bvid=str(x.get("bvid") or ""),
                title=strip_html(x.get("title")),
                owner_mid=mid,
                owner_name=name,
                view=as_int(stat.get("view")),
                danmaku=as_int(stat.get("danmaku")),
                duration=parse_duration(x.get("duration")),
            )
        )
    return out


def normalize_rank(raw: dict[str, Any]) -> list[RankItem]:
    out = []
    for x in raw.get("list") or []:
        videos = x.get("videos") if isinstance(x.get("videos"), list) else []
        bvid = str(x.get("bvid") or (videos[0].get("bvid") if videos else "") or "")
        mid, name = _owner(x.get("owner"))
        stat = x.get("stat") if isinstance(x.get("stat"), dict) else {}
        out.append(
            RankItem(
                bvid=bvid,
                title=strip_html(x.get("title")),
                owner_name=name,
                view=as_int(stat.get("view")),
                danmaku=as_int(stat.get("danmaku")),
                duration=parse_duration(x.get("duration")),
            )
        )
    return out


def normalize_favorite_folders(raw: dict[str, Any]) -> list[FavoriteFolder]:
    return [
        FavoriteFolder(
            media_id=to_id(x.get("id")),
            title=str(x.get("title") or ""),
            count=as_int(x.get("media_count")),
            fav_state=as_int(x.get("fav_state")),
        )
        for x in raw.get("list") or []
    ]


def normalize_fav_items(raw: dict[str, Any]) -> list[FavItem]:
    out = []
    for x in raw.get("medias") or []:
        upper = x.get("upper") if isinstance(x.get("upper"), dict) else {}
        cnt = x.get("cnt_info") if isinstance(x.get("cnt_info"), dict) else {}
        out.append(
            FavItem(
                bvid=str(x.get("bvid") or ""),
                title=strip_html(x.get("title")),
                upper=str(upper.get("name") or ""),
                view=as_int(cnt.get("play")),
                duration=parse_duration(x.get("duration")),
                fav_time=as_int(x.get("fav_time")),
                intro=strip_html(x.get("intro")),
                pubtime=as_int(x.get("pubtime")),
            )
        )
    return out


def normalize_history(raw: Any) -> list[HistoryItem]:
    # SDK 17.4.2 的 get_self_history 直接返回 list；其他版本可能包一层 {"list": ...}
    entries = raw if isinstance(raw, list) else (raw.get("list") or [])
    out = []
    for x in entries:
        hist = x.get("history") if isinstance(x.get("history"), dict) else {}
        videos = x.get("videos") if isinstance(x.get("videos"), list) else []
        owner = x.get("owner") if isinstance(x.get("owner"), dict) else {}
        bvid = str(
            x.get("bvid")
            or hist.get("bvid")
            or (videos[0].get("bvid") if videos else "")
            or ""
        )
        out.append(
            HistoryItem(
                bvid=bvid,
                title=strip_html(x.get("title")),
                author=str(x.get("author_name") or owner.get("name") or ""),
                view_at=as_int(x.get("view_at")),
                progress=as_int(x.get("progress")),
                duration=as_int(x.get("duration")),
            )
        )
    return out


# ---------- 私信 ----------


@dataclass(frozen=True)
class DMSession:
    talker_uid: str
    last_text: str
    ts: int
    unread: int
    session_type: int


@dataclass(frozen=True)
class DMMessage:
    msg_key: str
    sender_uid: str
    text: str
    ts: int
    msg_type: int


def _dm_text(content: Any) -> str:
    if not isinstance(content, str):
        return "" if content is None else str(content).strip()
    try:
        obj = json.loads(content)
    except ValueError:
        return content.strip()
    if not isinstance(obj, dict):
        return content.strip()
    text = obj.get("content")
    if text is None:
        text = obj.get("text")
    return "" if text is None else str(text).strip()


def _us_to_s(value: Any) -> int:
    """B 站时间戳可能是秒/毫秒/微秒，按量级归一成秒。"""
    n = as_int(value)
    if n >= 100_000_000_000_000:   # µs
        return n // 1_000_000
    if n >= 100_000_000_000:       # ms
        return n // 1_000
    return n                       # s


def normalize_dm_sessions(raw: dict[str, Any]) -> list[DMSession]:
    out = []
    for x in raw.get("session_list") or []:
        last = x.get("last_msg") if isinstance(x.get("last_msg"), dict) else {}
        out.append(
            DMSession(
                talker_uid=to_id(x.get("talker_id")),
                last_text=_dm_text(last.get("content")),
                ts=_us_to_s(x.get("session_ts")),
                unread=as_int(x.get("unread_count")),
                session_type=as_int(x.get("session_type")),
            )
        )
    return out


def normalize_dm_messages(raw: dict[str, Any]) -> list[DMMessage]:
    out = []
    for x in raw.get("messages") or []:
        out.append(
            DMMessage(
                msg_key=to_id(x.get("msg_key")),
                sender_uid=to_id(x.get("sender_uid")),
                text=_dm_text(x.get("content")),
                ts=as_int(x.get("timestamp")),
                msg_type=as_int(x.get("msg_type")),
            )
        )
    out.sort(key=lambda m: m.ts)
    return out

def strict_int(value: Any, field: str) -> int:
    """回读值必须是 int（bool 除外）或可无损转 int 的字符串。

    不能用 as_int 默认 0：读不到/坏值会被当成「实际值为 0」，
    让 coin/unfollow 这类核验给出错误结论。
    """
    if not isinstance(value, bool):
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            text = value.strip()
            if text.lstrip("+-").isdigit():
                return int(text)
    raise ValueError(f"{field} 不是可解析的整数：{value!r}")
