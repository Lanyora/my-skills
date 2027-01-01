"""工具注册表：一工具一动作，schema 各自独立。

handler 只做三件事：校验参数 → 调 L2 → 交给渲染。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from ..endpoints import auth, discover, user, video
from ..endpoints import dm as dm_api
from ..endpoints import favorite as favorite_api
from ..endpoints import mine
from ..usecases import brief as brief_uc
from ..usecases import debrief as debrief_uc
from ..usecases import thread as thread_uc
from ..usecases.writes import WriteService
from ..kernel.errors import invalid_input
from . import guard, render
from .detail import Detail, parse_detail

Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Handler


def _int(args: dict[str, Any], key: str, default: int, lo: int = 1, hi: int = 10000) -> int:
    raw = args.get(key, default)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise invalid_input(f"{key} 必须是整数")
    if isinstance(raw, float) and not raw.is_integer():
        raise invalid_input(f"{key} 必须是整数，收到 {raw!r}")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise invalid_input(f"{key} 必须是整数，收到 {raw!r}") from None
    if value < lo or value > hi:
        raise invalid_input(f"{key} 超出范围 [{lo}, {hi}]：{value}")
    return value


def _enum(args: dict[str, Any], key: str, default: str, allowed: tuple[str, ...]) -> str:
    value = str(args.get(key) or default).strip().lower()
    if value not in allowed:
        raise invalid_input(f"{key} 只能是 {'/'.join(allowed)}，收到 {value!r}")
    return value


def _text(args: dict[str, Any], key: str, default: str = "") -> str:
    value = args.get(key, default)
    return "" if value is None else str(value).strip()


def _detail(args: dict[str, Any]) -> Detail:
    return parse_detail(args.get("detail"))


def _schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


_BVID = {"type": "string", "description": "BV 号，如 BV1WfJr6kE6H"}
_PAGE = {"type": "integer", "minimum": 1, "maximum": 10000, "description": "分P，默认 1"}
_DETAIL = {
    "type": "string",
    "enum": ["brief", "standard", "full"],
    "description": "返回详略，默认 brief",
}
_MAX = {
    "type": "integer",
    "minimum": 1,
    "maximum": 50,
    "description": "返回条数上限",
}


# ---------- handlers ----------


async def _h_video_info(args):
    detail = _detail(args)
    v = await video.info(_text(args, "bvid"), page=_int(args, "page", 1))
    return render.video(v, detail)


async def _h_video_subtitle(args):
    detail = _detail(args)
    s = await video.subtitle(
        _text(args, "bvid"), page=_int(args, "page", 1), lang=_text(args, "lang") or None
    )
    return render.subtitle(s, detail, max_chars=_int(args, "max_chars", 0, 0, 50000))


async def _h_video_danmaku(args):
    detail = _detail(args)
    bucket = _int(args, "bucket", 30, 5, 300)
    top = _int(args, "top", 5, 1, 20)
    items = await video.danmaku(_text(args, "bvid"), page=_int(args, "page", 1))
    if detail is Detail.FULL:
        return {
            "notice": guard.notice_for("video_danmaku"),
            "total": len(items),
            "items": render.danmaku_raw(items, _int(args, "max_items", 2000)),
        }
    payload = render.danmaku_buckets(
        items, bucket=bucket, top=top, notice=guard.notice_for("video_danmaku")
    )
    if detail is Detail.STANDARD:
        payload["items"] = render.danmaku_raw(items, _int(args, "max_items", 100, 1, 5000))
    return payload


async def _h_video_comments(args):
    detail = _detail(args)
    page = await video.comments(
        _text(args, "bvid"),
        page=_int(args, "page", 1, 1, 1000),
        sort=_enum(args, "sort", "hot", ("hot", "time")),
    )
    return render.comments(page, detail, max_items=_int(args, "max_items", 6, 1, 100))


async def _h_video_related(args):
    items = await video.related(_text(args, "bvid"))
    return render.related(items, max_items=_int(args, "max_items", 10, 1, 50))


async def _h_video_ai(args):
    summary = await video.ai(_text(args, "bvid"), page=_int(args, "page", 1))
    return render.ai(summary)


# 楼中楼默认条数：brief 6 / standard 20 / full 100（100 = 5 页 × 20 的整树上限）
_THREAD_MAX_ITEMS = {"brief": 6, "standard": 20, "full": 100}


async def _h_video_frames(args):
    detail = _detail(args)
    fs = await video.frames(_text(args, "bvid"), page=_int(args, "page", 1))
    return render.frames(fs, detail)


async def _h_video_chapters(args):
    detail = _detail(args)
    cs = await video.chapters(_text(args, "bvid"), page=_int(args, "page", 1))
    return render.chapters(cs, detail)


async def _h_comment_thread(args):
    detail = _detail(args)
    tree = await thread_uc.build(
        _text(args, "bvid"),
        _text(args, "rpid"),
        page=_int(args, "page", 1),
        max_items=_int(args, "max_items", _THREAD_MAX_ITEMS[detail.value], 1, 100),
    )
    return render.thread(tree, detail)


def _writes() -> WriteService:
    return WriteService()


def _flags(args: dict[str, Any]) -> dict[str, Any]:
    return {
        "confirm": args.get("confirm") is True,
        "defer": args.get("defer_to_approval") is True,
        "reason": (_text(args, "reason") or None) and _text(args, "reason")[:500],
    }


async def _h_like(args):
    result = await _writes().like(_text(args, "bvid"), on=True, **_flags(args))
    return render.write(result)


async def _h_unlike(args):
    result = await _writes().like(_text(args, "bvid"), on=False, **_flags(args))
    return render.write(result)


async def _h_follow(args):
    return render.write(await _writes().follow(_text(args, "uid"), on=True, **_flags(args)))


async def _h_unfollow(args):
    return render.write(await _writes().follow(_text(args, "uid"), on=False, **_flags(args)))


async def _h_coin(args):
    num = _int(args, "num", 1, 1, 2)
    return render.write(
        await _writes().coin(
            _text(args, "bvid"), num=num, like=args.get("like") is True, **_flags(args)
        )
    )


async def _h_triple(args):
    return render.write(await _writes().triple(_text(args, "bvid"), **_flags(args)))


async def _h_comment_add(args):
    result = await _writes().comment_add(
        _text(args, "bvid"),
        _text(args, "text"),
        root=_text(args, "root") or None,
        parent=_text(args, "parent") or None,
        **_flags(args),
    )
    return render.write(result)


async def _h_comment_delete(args):
    result = await _writes().comment_delete(
        _text(args, "bvid"), _text(args, "rpid"), **_flags(args)
    )
    return render.write(result)


async def _h_dynamic_delete(args):
    result = await _writes().dynamic_delete(_text(args, "dyn_id"), **_flags(args))
    return render.write(result)


async def _h_video_brief(args):
    detail = _detail(args)
    answer = await brief_uc.build(_text(args, "bvid"), page=_int(args, "page", 1))
    return render.brief(answer, detail)


async def _h_video_debrief(args):
    detail = _detail(args)
    answer = await debrief_uc.build(_text(args, "bvid"), page=_int(args, "page", 1))
    return render.debrief(answer, detail)


async def _h_user_profile(args):
    return render.user_profile(await user.profile(_text(args, "uid")))


async def _h_user_videos(args):
    page = await user.videos(
        _text(args, "uid"),
        page=_int(args, "page", 1),
        order=_enum(args, "order", "pubdate", ("pubdate", "click")),
    )
    return render.user_videos(page, max_items=_int(args, "max_items", 10, 1, 50))


async def _h_search_video(args):
    keyword = _text(args, "keyword")
    if not keyword:
        raise invalid_input("keyword 不能为空")
    items = await discover.search_video(
        keyword,
        page=_int(args, "page", 1),
        order=_enum(args, "order", "totalrank", ("totalrank", "click", "pubdate", "dm")),
    )
    return render.search(items, max_items=_int(args, "max_items", 10, 1, 50))


async def _h_hot(args):
    return render.hot(await discover.hot(), max_items=_int(args, "max_items", 20, 1, 50))


async def _h_rank(args):
    day = _int(args, "day", 3, 3, 7)
    if day not in (3, 7):
        raise invalid_input("day 只能是 3 或 7")
    return render.rank(await discover.rank(day=day), max_items=_int(args, "max_items", 20, 1, 50))


async def _h_mine_favorites(args):
    return render.favorites(
        await mine.favorites(), max_items=_int(args, "max_items", 20, 1, 50)
    )


async def _h_mine_favorite_items(args):
    items = await mine.favorite_items(
        _text(args, "media_id"), page=_int(args, "page", 1)
    )
    return render.favorite_items(items, max_items=_int(args, "max_items", 20, 1, 50))


async def _h_mine_history(args):
    items = await mine.history(page=_int(args, "page", 1, 1, 1000))
    return render.history(items, max_items=_int(args, "max_items", 20, 1, 50))


async def _h_favorite_folders(args):
    bvid = _text(args, "bvid") or None
    items = await favorite_api.my_folders(bvid=bvid)
    return render.favorite_folders(items, max_items=_int(args, "max_items", 20, 1, 50))


async def _h_favorite_add(args):
    result = await _writes().favorite(
        _text(args, "bvid"), media_id=_text(args, "media_id") or None, **_flags(args)
    )
    return render.write(result)


async def _h_favorite_remove(args):
    result = await _writes().favorite_remove(
        _text(args, "bvid"), media_id=_text(args, "media_id") or None, **_flags(args)
    )
    return render.write(result)


async def _h_favorite_folder_create(args):
    result = await _writes().favorite_folder_create(
        _text(args, "title"), intro=_text(args, "intro"),
        private=args.get("private") is True, **_flags(args)
    )
    return render.write(result)


async def _h_favorite_folder_delete(args):
    result = await _writes().favorite_folder_delete(
        _text(args, "media_id"), **_flags(args)
    )
    return render.write(result)


async def _h_favorite_move(args):
    result = await _writes().favorite_move(
        _text(args, "bvid"), _text(args, "to_media_id"),
        from_media_id=_text(args, "from_media_id") or None, **_flags(args)
    )
    return render.write(result)


async def _h_dm_sessions(args):
    items = await dm_api.sessions(session_type=_int(args, "session_type", 4, 1, 4))
    return render.dm_sessions(items, max_items=_int(args, "max_items", 20, 1, 50))


async def _h_dm_messages(args):
    uid = _text(args, "uid")
    items = await dm_api.messages(uid)
    return render.dm_messages(uid, items, max_items=_int(args, "max_items", 20, 1, 50))


async def _h_dm_send(args):
    result = await _writes().dm_send(
        _text(args, "uid"), _text(args, "text"), **_flags(args)
    )
    return render.write(result)


async def _h_op_status(args):
    from .. import runtime

    idem_key = _text(args, "idem_key")
    if not idem_key:
        raise invalid_input("idem_key 不能为空")
    row = runtime.get().audit.find_by_idem(idem_key)
    if not row:
        return {
            "found": False,
            "idem_key": idem_key,
            "hint": "该幂等键没有记录；若距预览已超过幂等窗口，键会变，请用本次 confirm 返回的 idem_key 再查",
        }
    returned = row["returned_ids"]
    if isinstance(returned, str):
        import json as _json

        try:
            returned = _json.loads(returned)
        except ValueError:
            pass
    return {
        "found": True,
        "op_id": row["op_id"],
        "idem_key": row["idem_key"],
        "action": row["action"],
        "status": row["status"],
        "code": row["code"],
        "message": row["message"],
        "target_id": row["target_id"],
        "returned_ids": returned,
        "ts": row["ts"],
    }


async def _h_auth_status(args):
    return await auth.status()


# ---------- 注册表 ----------

TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "video_info",
        "读 B 站视频元信息：标题、UP 主、时长、播放/点赞/投币/收藏、发布时间、简介、分P 列表。",
        _schema({"bvid": _BVID, "page": _PAGE, "detail": _DETAIL}, ["bvid"]),
        _h_video_info,
    ),
    ToolSpec(
        "video_subtitle",
        "读视频字幕（需要登录）。默认给前 1200 字与总段数；detail=full 给全文。",
        _schema(
            {
                "bvid": _BVID,
                "page": _PAGE,
                "lang": {"type": "string", "description": "语言代码，如 zh-Hans/ai-zh/en"},
                "max_chars": {"type": "integer", "minimum": 0, "maximum": 50000,
                              "description": "0 表示按 detail 档位自动"},
                "detail": _DETAIL,
            },
            ["bvid"],
        ),
        _h_video_subtitle,
    ),
    ToolSpec(
        "video_danmaku",
        "看弹幕反应。默认按 30 秒分桶给 top5 热区与代表弹幕；detail=full 给原始条目。",
        _schema(
            {
                "bvid": _BVID,
                "page": _PAGE,
                "bucket": {"type": "integer", "minimum": 5, "maximum": 300},
                "top": {"type": "integer", "minimum": 1, "maximum": 20},
                "max_items": {"type": "integer", "minimum": 1, "maximum": 5000},
                "detail": _DETAIL,
            },
            ["bvid"],
        ),
        _h_video_danmaku,
    ),
    ToolSpec(
        "video_comments",
        "读视频评论（热评/最新）。昵称与 mid 已打码，正文默认截断 160 字。",
        _schema(
            {
                "bvid": _BVID,
                "page": {"type": "integer", "minimum": 1, "maximum": 1000, "description": "评论页码"},
                "sort": {"type": "string", "enum": ["hot", "time"]},
                "max_items": {"type": "integer", "minimum": 1, "maximum": 100},
                "detail": _DETAIL,
            },
            ["bvid"],
        ),
        _h_video_comments,
    ),
    ToolSpec(
        "video_related",
        "读相关推荐视频（瘦字段：bvid/标题/UP/播放/时长）。",
        _schema({"bvid": _BVID, "max_items": _MAX}, ["bvid"]),
        _h_video_related,
    ),
    ToolSpec(
        "video_ai",
        "读 B 站站内 AI 总结（摘要 + 大纲）。没有或未登录时返回明确错误。",
        _schema({"bvid": _BVID, "page": _PAGE}, ["bvid"]),
        _h_video_ai,
    ),
    ToolSpec(
        "video_frames",
        "视频封面与故事板（storyboard sprites）：给 sprite 图 URL、格子布局、帧数；"
        "detail=full 给每帧秒数。默认只给布局不给帧表——别下载 sprite（单张约 540KB）。"
        "定位公式：sprite=i//100, row=(i%100)//10, col=i%10, box=[col*480, row*270, ...]；"
        "时间点只能按 index[i] 取（不等间隔，不能按 i*间隔 推）。",
        _schema({"bvid": _BVID, "page": _PAGE, "detail": _DETAIL}, ["bvid"]),
        _h_video_frames,
    ),
    ToolSpec(
        "video_chapters",
        "读视频章节/时间轴（UP 主打的段落标记，from/to/content）。"
        "没有章节时返回空列表并给出分P 作为替代；章节与分P 不是一回事。",
        _schema({"bvid": _BVID, "page": _PAGE, "detail": _DETAIL}, ["bvid"]),
        _h_video_chapters,
    ),
    ToolSpec(
        "comment_thread",
        "读一条评论下的楼中楼整树（需要根评论 rpid，可从 video_comments 的 rpid 字段拿）。"
        "按时间升序，每页 20 条，最多取 5 页（100 条），会显式回吐 total/truncated/pages_fetched。"
        "昵称与 mid 已打码。rpid 必须是根评论：传子评论的 rpid 上游也返回整棵树（不报错），"
        "但会把楼主标错；rpid 与 bvid 必须同源。",
        _schema(
            {
                "bvid": _BVID,
                "rpid": {"type": "string",
                         "description": "根评论 rpid（字符串，勿转数字）"},
                "page": {"type": "integer", "minimum": 1, "maximum": 10000,
                         "description": "起始页（跳过前面的回复），默认 1"},
                "max_items": {"type": "integer", "minimum": 1, "maximum": 100,
                              "description": "总条数上限，默认按 detail"},
                "detail": _DETAIL,
            },
            ["bvid", "rpid"],
        ),
        _h_comment_thread,
    ),
    ToolSpec(
        "like",
        "给视频点赞。默认只返回预览；必须 confirm=true 才真正写入，结果进审计台账。"
        "写后回读不一致/失败会记 uncertain，可用 op_status 按 idem_key 查原因。",
        _schema({"bvid": _BVID, "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False},
                 "reason": {"type": "string"}}, ["bvid"]),
        _h_like,
    ),
    ToolSpec(
        "unlike",
        "取消点赞。规则同 like：默认预览，confirm=true 才写。"
        "写后回读不一致/失败会记 uncertain，可用 op_status 按 idem_key 查原因。",
        _schema({"bvid": _BVID, "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False}},
                ["bvid"]),
        _h_unlike,
    ),
    ToolSpec(
        "follow",
        "关注一个 UP 主。默认预览；confirm=true 才真正关注，写审计。"
        "写后回读不一致/失败会记 uncertain，可用 op_status 按 idem_key 查原因。",
        _schema({"uid": {"type": "string", "description": "数字 UID"},
                 "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False},
                 "reason": {"type": "string"}}, ["uid"]),
        _h_follow,
    ),
    ToolSpec(
        "unfollow",
        "取关一个 UP 主。默认预览；confirm=true 才真正取关。"
        "写后回读不一致/失败会记 uncertain，可用 op_status 按 idem_key 查原因。",
        _schema({"uid": {"type": "string", "description": "数字 UID"},
                 "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False}},
                ["uid"]),
        _h_unfollow,
    ),
    ToolSpec(
        "coin",
        "给视频投币（1 或 2 枚，可选顺带点赞）。默认预览；confirm=true 才真正投。"
        "写后回读不一致/失败会记 uncertain，可用 op_status 按 idem_key 查原因。",
        _schema({"bvid": _BVID,
                 "num": {"type": "integer", "enum": [1, 2], "default": 1},
                 "like": {"type": "boolean", "default": False,
                          "description": "投币时是否顺带点赞"},
                 "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False},
                 "reason": {"type": "string"}}, ["bvid"]),
        _h_coin,
    ),
    ToolSpec(
        "triple",
        "一键三连（点赞+投币+收藏）。默认预览；confirm=true 才真正执行。"
        "写后回读不一致/失败会记 uncertain，可用 op_status 按 idem_key 查原因。",
        _schema({"bvid": _BVID,
                 "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False},
                 "reason": {"type": "string"}}, ["bvid"]),
        _h_triple,
    ),
    ToolSpec(
        "comment_add",
        "发评论（给 root/parent 就是楼中楼回复）。默认只返回预览；confirm=true 才真正发出，返回 rpid 并写审计。"
        "回执成功但拿不到 rpid 会记 uncertain，可用 op_status 按 idem_key 查原因。",
        _schema({"bvid": _BVID, "text": {"type": "string", "description": "评论正文，≤1000 字"},
                 "root": {"type": "string", "description": "楼中楼根 rpid（可选）"},
                 "parent": {"type": "string", "description": "直接回复的 rpid（可选）"},
                 "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False},
                 "reason": {"type": "string"}}, ["bvid", "text"]),
        _h_comment_add,
    ),
    ToolSpec(
        "comment_delete",
        "删自己的评论。默认预览；confirm=true 才删。"
        "写后回读不一致/失败会记 uncertain，可用 op_status 按 idem_key 查原因。",
        _schema({"bvid": _BVID, "rpid": {"type": "string", "description": "评论 rpid"},
                 "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False}},
                ["bvid", "rpid"]),
        _h_comment_delete,
    ),
    ToolSpec(
        "dynamic_delete",
        "删自己的动态。dyn_id 必须是字符串。默认预览；confirm=true 才删。"
        "结果不确定（如超时）会记 uncertain，可用 op_status 按 idem_key 查原因。",
        _schema({"dyn_id": {"type": "string", "description": "动态 id（字符串，勿转数字）"},
                 "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False}},
                ["dyn_id"]),
        _h_dynamic_delete,
    ),
    ToolSpec(
        "video_brief",
        "一次看懂一条视频：元信息 + 字幕要点（或 AI 总结）+ 弹幕热区 + 热评。默认约 1K token。",
        _schema({"bvid": _BVID, "page": _PAGE, "detail": _DETAIL}, ["bvid"]),
        _h_video_brief,
    ),
    ToolSpec(
        "video_debrief",
        "只看观众反应：弹幕 30s 热区 + 词频、评论热词与争议候选，不给字幕。适合「评论区在聊什么」。",
        _schema({"bvid": _BVID, "page": _PAGE, "detail": _DETAIL}, ["bvid"]),
        _h_video_debrief,
    ),
    ToolSpec(
        "user_profile",
        "读 UP 主资料：昵称、等级、签名、粉丝/关注数、认证。",
        _schema({"uid": {"type": "string", "description": "数字 UID"}}, ["uid"]),
        _h_user_profile,
    ),
    ToolSpec(
        "user_videos",
        "读 UP 主投稿列表，可按发布时间或播放量排序。",
        _schema(
            {
                "uid": {"type": "string", "description": "数字 UID"},
                "page": {"type": "integer", "minimum": 1, "maximum": 10000},
                "order": {"type": "string", "enum": ["pubdate", "click"]},
                "max_items": _MAX,
            },
            ["uid"],
        ),
        _h_user_videos,
    ),
    ToolSpec(
        "search_video",
        "搜索视频。候选只给 bvid/标题/UP/播放/时长，不给长简介。",
        _schema(
            {
                "keyword": {"type": "string"},
                "page": {"type": "integer", "minimum": 1, "maximum": 10000},
                "order": {"type": "string", "enum": ["totalrank", "click", "pubdate", "dm"]},
                "max_items": _MAX,
            },
            ["keyword"],
        ),
        _h_search_video,
    ),
    ToolSpec(
        "hot",
        "B 站当前热门视频列表。",
        _schema({"max_items": _MAX}),
        _h_hot,
    ),
    ToolSpec(
        "rank",
        "全站排行榜，day=3 或 7。",
        _schema(
            {
                "day": {"type": "integer", "enum": [3, 7]},
                "max_items": _MAX,
            }
        ),
        _h_rank,
    ),
    ToolSpec(
        "mine_favorites",
        "读我的收藏夹列表（需要登录）。",
        _schema({"max_items": _MAX}),
        _h_mine_favorites,
    ),
    ToolSpec(
        "mine_favorite_items",
        "读某个收藏夹里的视频（需要登录）。",
        _schema(
            {
                "media_id": {"type": "string", "description": "收藏夹 id，来自 mine_favorites"},
                "page": {"type": "integer", "minimum": 1, "maximum": 10000},
                "max_items": _MAX,
            },
            ["media_id"],
        ),
        _h_mine_favorite_items,
    ),
    ToolSpec(
        "mine_history",
        "读我的观看历史（需要登录）。",
        _schema({"page": {"type": "integer", "minimum": 1, "maximum": 1000}, "max_items": _MAX}),
        _h_mine_history,
    ),
    ToolSpec(
        "op_status",
        "按幂等键查一条写操作的审计状态（发没发过、成功还是不确定）。写超时后先查它，再决定要不要重试。",
        _schema({"idem_key": {"type": "string", "description": "写操作预览返回的 idem_key"}},
                ["idem_key"]),
        _h_op_status,
    ),
    ToolSpec(
        "favorite_folders",
        "我的收藏夹列表；带 bvid 时返回每个收藏夹的 fav_state（1=已收藏）。",
        _schema({"bvid": _BVID,
                 "max_items": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}}),
        _h_favorite_folders,
    ),
    ToolSpec(
        "favorite_add",
        "把视频收藏到指定收藏夹（不传 media_id 用第一个收藏夹）。默认预览；"
        "confirm=true 才写，写后回读 has_favoured 核验，结果进审计。",
        _schema({"bvid": _BVID,
                 "media_id": {"type": "string", "description": "收藏夹 id，可先用 favorite_folders 查"},
                 "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False},
                 "reason": {"type": "string"}}, ["bvid"]),
        _h_favorite_add,
    ),
    ToolSpec(
        "favorite_remove",
        "取消收藏；不传 media_id 时从所有已收藏的收藏夹移除。默认预览；confirm=true 才写。",
        _schema({"bvid": _BVID,
                 "media_id": {"type": "string", "description": "只从该收藏夹移除"},
                 "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False},
                 "reason": {"type": "string"}}, ["bvid"]),
        _h_favorite_remove,
    ),
    ToolSpec(
        "favorite_folder_create",
        "新建收藏夹。默认预览；confirm=true 才写，写后回读收藏夹列表核验，结果进审计。",
        _schema({"title": {"type": "string", "minLength": 1, "maxLength": 40},
                 "intro": {"type": "string", "maxLength": 200},
                 "private": {"type": "boolean", "default": False},
                 "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False},
                 "reason": {"type": "string"}}, ["title"]),
        _h_favorite_folder_create,
    ),
    ToolSpec(
        "favorite_folder_delete",
        "删除收藏夹（夹内视频会一并删除，不可恢复）。默认预览；confirm=true 才写。",
        _schema({"media_id": {"type": "string", "description": "收藏夹 id，可先用 favorite_folders 查"},
                 "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False},
                 "reason": {"type": "string"}}, ["media_id"]),
        _h_favorite_folder_delete,
    ),
    ToolSpec(
        "favorite_move",
        "把视频从一个收藏夹移到另一个（不传 from_media_id 时取第一个已收藏的夹）。"
        "默认预览；confirm=true 才写，写后回读目标夹核验。",
        _schema({"bvid": _BVID,
                 "to_media_id": {"type": "string", "description": "目标收藏夹 id"},
                 "from_media_id": {"type": "string", "description": "源收藏夹 id，可省"},
                 "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False},
                 "reason": {"type": "string"}}, ["bvid", "to_media_id"]),
        _h_favorite_move,
    ),
    ToolSpec(
        "dm_sessions",
        "私信会话列表（1 私聊 / 2 应援团 / 3 通知 / 4 全部）。返回 talker_uid、最后一条、未读数。",
        _schema({"session_type": {"type": "integer", "enum": [1, 2, 3, 4], "default": 4},
                 "max_items": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}}),
        _h_dm_sessions,
    ),
    ToolSpec(
        "dm_messages",
        "与某个用户的最近私信（时间升序，最多 50 条）。需要登录。",
        _schema({"uid": {"type": "string", "description": "数字 UID"},
                 "max_items": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}},
                ["uid"]),
        _h_dm_messages,
    ),
    ToolSpec(
        "dm_send",
        "给某个用户发私信。默认预览；confirm=true 才写，写后回读消息列表核验，"
        "回读暂未看到会记 uncertain（可能有延迟）。",
        _schema({"uid": {"type": "string", "description": "数字 UID"},
                 "text": {"type": "string", "minLength": 1, "maxLength": 1000},
                 "confirm": {"type": "boolean", "default": False},
                 "defer_to_approval": {"type": "boolean", "default": False},
                 "reason": {"type": "string"}}, ["uid", "text"]),
        _h_dm_send,
    ),
    ToolSpec(
        "auth_status",
        "查看登录态：是否已登录、mid 与昵称。",
        _schema({}),
        _h_auth_status,
    ),
)


def by_name() -> dict[str, ToolSpec]:
    return {spec.name: spec for spec in TOOLS}
