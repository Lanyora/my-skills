"""唯一 import bilibili_api 与 httpx 的地方。

SDK 升级 / 异常语义变化，只改这个文件。
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from bilibili_api import Credential
from bilibili_api import comment as sdk_comment
from bilibili_api import favorite_list
from bilibili_api import hot as sdk_hot
from bilibili_api import rank as sdk_rank
from bilibili_api import search as sdk_search
from bilibili_api import session as sdk_session
from bilibili_api import user as sdk_user
from bilibili_api import video as sdk_video
from bilibili_api.utils.aid_bvid_transformer import aid2bvid, bvid2aid

from ..kernel.errors import BiliError, invalid_input, not_logged_in
from ..transport.creds import CredentialStore

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) bili-cli/0.1"


def to_aid(bvid: str) -> str:
    try:
        return str(bvid2aid(bvid))
    except Exception as exc:  # SDK 对非法 bvid 抛得五花八门
        raise invalid_input(f"无法解析 bvid：{bvid}", next="传 BV1xxxxxxxxx 形式") from exc


def to_bvid(aid: str) -> str:
    return aid2bvid(int(aid))


def build_credential(store: CredentialStore | None = None) -> Credential | None:
    cred = (store or CredentialStore()).load()
    if not cred:
        return None
    return Credential(
        sessdata=cred.sessdata or None,
        bili_jct=cred.bili_jct or None,
        buvid3=cred.buvid3 or None,
        dedeuserid=cred.dedeuserid or None,
        ac_time_value=cred.ac_time_value or None,
    )


def _video(bvid: str):
    return sdk_video.Video(bvid=bvid, credential=build_credential())


# ---------- 视频 ----------


async def fetch_video_info(bvid: str) -> dict[str, Any]:
    return await _video(bvid).get_info()


async def fetch_subtitle_tracks(bvid: str, cid: str) -> dict[str, Any]:
    return await _video(bvid).get_subtitle(cid=int(cid))


async def fetch_subtitle_json(url: str, timeout: float) -> dict[str, Any]:
    if url.startswith("//"):
        url = "https:" + url
    async with httpx.AsyncClient(
        timeout=timeout, follow_redirects=True, headers={"User-Agent": UA}
    ) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.json()


async def fetch_danmaku(bvid: str, cid: str) -> list[Any]:
    return await _video(bvid).get_danmakus(cid=int(cid))


async def fetch_comments(aid: str, page: int, sort: str) -> dict[str, Any]:
    order = sdk_comment.OrderType.LIKE if sort == "hot" else sdk_comment.OrderType.TIME
    return await sdk_comment.get_comments(
        int(aid),
        sdk_comment.CommentResourceType.VIDEO,
        page_index=page,
        order=order,
        credential=build_credential(),
    )


async def fetch_related(bvid: str) -> Any:
    return await _video(bvid).get_related()


async def fetch_ai(bvid: str, cid: str) -> dict[str, Any]:
    return await _video(bvid).get_ai_conclusion(cid=int(cid))


# ---------- 内容深度（M7） ----------
# 这两条接口不走 SDK 的理由（升级 bilibili_api 时优先回归）：
#   * /x/player/videoshot：SDK 只有 data/api/video.json 里的接口定义，17.4.2 没有
#     任何 Python 封装（`grep -rn videoshot --include=*.py` 零命中）；
#   * /x/player/v2：SDK 的 Video.get_player_info 标了 verify=True，未登录直接
#     raise CredentialNoSessdataException，会把公开数据变成「必须登录」。
# 两条都实测「无 cookie、无 WBI 签名」可用，所以自己发 GET。

_VIDEOSHOT_URL = "https://api.bilibili.com/x/player/videoshot"
_PLAYER_V2_URL = "https://api.bilibili.com/x/player/v2"

# 「稿件的缩略图不存在」：等价于这个稿件没有故事板，不是错误。
STORYBOARD_NO_THUMB = 10008


class _CodeError(Exception):
    """上游 code != 0 的业务错误。

    只带 code/message，不自己造 BiliError：交给 L1 的 from_exception 统一分类，
    否则 -412/-509 会被归成普通 upstream_error、熔断也不会触发。
    """

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


async def _get_json(
    url: str, params: dict[str, Any], *, referer: str = "", timeout: float = 20.0
) -> dict[str, Any]:
    """原生 GET → JSON 对象。UA 复用 UA；Referer 只给需要的接口（防盗链实测没有）。"""
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    async with httpx.AsyncClient(
        timeout=timeout, follow_redirects=True, headers=headers
    ) as client:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        try:
            payload = resp.json()
        except ValueError as exc:
            # 风控页 / 接口变更会返回 HTML（如 /pvideo 对 UGC 就是这样）
            raise BiliError(
                "upstream_error",
                "上游返回的不是 JSON（可能是风控页或接口变更）",
                next="退避后再试；持续如此就换接口",
            ) from exc
    if not isinstance(payload, dict):
        raise BiliError("upstream_error", "上游返回结构异常：不是 JSON 对象")
    return payload


def _checked(payload: dict[str, Any]) -> dict[str, Any]:
    """code != 0 时抛 _CodeError；code 缺省或不可解析按成功处理（不猜语义）。"""
    raw = payload.get("code", 0)
    try:
        code = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        code = 0
    if code:
        raise _CodeError(
            code,
            str(payload.get("message") or payload.get("msg") or f"B站返回 {code}"),
        )
    return payload


async def fetch_storyboard(
    bvid: str, cid: str, timeout: float = 20.0
) -> dict[str, Any]:
    """GET /x/player/videoshot?index=1；原样返回 data（结构见 m7-design §2.2）。

    `index` 是每帧秒数表（不等间隔、首元素常重复 0），只能原样带出去；
    没有缩略图（10008）时返回 {}，由 L2 降级成 cover-only。
    timeout 由 L2 传 `Transport.timeout`（先例：fetch_subtitle_json）。
    """
    try:
        payload = _checked(
            await _get_json(
                _VIDEOSHOT_URL,
                {"bvid": bvid, "cid": cid, "index": 1},
                referer=f"https://www.bilibili.com/video/{bvid}",
                timeout=timeout,
            )
        )
    except _CodeError as exc:
        if exc.code == STORYBOARD_NO_THUMB:
            return {}
        raise
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


async def fetch_sub_replies(
    aid: str, rpid: str, page: int, size: int, timeout: float | None = None
) -> dict[str, Any]:
    """楼中楼单页。SDK 这个方法没有 raise_for_no_sessdata，未登录也能读。

    SDK 没有 per-call timeout（只有进程级的 request_settings，默认 30s），
    所以在这一层用 wait_for 兜一次；超时值由 L2 传 `Transport.timeout`，
    L1 的 `Transport.call` 还会再兜一层（两层同源，不会叠加成 2×timeout）。
    """
    call = sdk_comment.Comment(
        int(aid),
        sdk_comment.CommentResourceType.VIDEO,
        int(rpid),
        credential=build_credential(),
    ).get_sub_comments(page_index=page, page_size=size)
    if timeout:
        return await asyncio.wait_for(call, timeout)
    return await call


async def fetch_view_points(
    bvid: str, cid: str, aid: str, timeout: float = 20.0
) -> dict[str, Any]:
    """GET /x/player/v2（无 WBI、无 cookie 可用）。

    只回 {"view_points": [...]}：完整 player/v2 有 40+ 键（subtitle/options/…），
    全量进缓存会把 SQLite 撑大且没有用处。
    """
    try:
        payload = _checked(
            await _get_json(
                _PLAYER_V2_URL,
                {"aid": aid, "cid": cid, "web_location": "1315873"},
                referer=f"https://www.bilibili.com/video/{bvid}",
                timeout=timeout,
            )
        )
    except _CodeError as exc:
        if exc.code == -403:
            # 原生接口不带 WBI 能过属未文档化行为，收紧后先以「要登录」呈现
            raise not_logged_in(
                next="章节接口需要登录了（上游收紧了匿名访问）；登录后重试，或跳过章节"
            ) from exc
        raise
    data = payload.get("data")
    points = data.get("view_points") if isinstance(data, dict) else None
    return {"view_points": points or []}


# 写后回读：SDK 的方法名与返回形状只出现在这里，endpoints 只做归一化。


async def fetch_liked(bvid: str) -> Any:
    """是否已点赞。返回 0/1（int）。"""
    return await _video(bvid).has_liked()


async def fetch_pay_coins(bvid: str) -> Any:
    """已投硬币数（int）。"""
    return await _video(bvid).get_pay_coins()


async def fetch_favoured(bvid: str) -> Any:
    """是否已收藏（bool）。"""
    return await _video(bvid).has_favoured()


# ---------- 用户 ----------


async def fetch_user_info(uid: str) -> dict[str, Any]:
    return await sdk_user.User(int(uid), credential=build_credential()).get_user_info()


async def fetch_relation(uid: str) -> dict[str, Any]:
    """关系统计（粉丝/关注数），对应 relation/stat。"""
    return await sdk_user.User(int(uid), credential=build_credential()).get_relation_info()


async def fetch_relation_attribute(uid: str) -> dict[str, Any]:
    """当前账号与目标用户的关系，含 relation.attribute（与 fetch_relation 的统计接口不同）。"""
    return await sdk_user.User(int(uid), credential=build_credential()).get_relation()


async def fetch_user_videos(uid: str, page: int, order: str) -> dict[str, Any]:
    order_enum = sdk_user.VideoOrder.PUBDATE if order == "pubdate" else sdk_user.VideoOrder.CLICK
    return await sdk_user.User(int(uid), credential=build_credential()).get_videos(
        pn=page, ps=30, order=order_enum
    )


# ---------- 发现 ----------

_SEARCH_ORDER = {
    "totalrank": sdk_search.OrderVideo.TOTALRANK,
    "click": sdk_search.OrderVideo.CLICK,
    "pubdate": sdk_search.OrderVideo.PUBDATE,
    "dm": sdk_search.OrderVideo.DM,
}


async def fetch_search_video(keyword: str, page: int, order: str) -> dict[str, Any]:
    return await sdk_search.search_by_type(
        keyword, sdk_search.SearchObjectType.VIDEO,
        order_type=_SEARCH_ORDER[order], page=page,
    )


async def fetch_hot() -> dict[str, Any]:
    return await sdk_hot.get_hot_videos()


async def fetch_rank(day: int) -> dict[str, Any]:
    return await sdk_rank.get_rank(day=sdk_rank.RankDayType(day))


# ---------- 我的 ----------


async def fetch_self_mid() -> str:
    info = await sdk_user.get_self_info(credential=build_credential())
    return str(info.get("mid") or "")


async def fetch_self_info() -> dict[str, Any]:
    return await sdk_user.get_self_info(credential=build_credential())


async def fetch_favorite_items(media_id: str, page: int) -> dict[str, Any]:
    return await favorite_list.get_video_favorite_list_content(
        int(media_id), page=page, credential=build_credential()
    )


async def fetch_history(page: int) -> list[Any]:
    return await sdk_user.get_self_history(page_num=page, credential=build_credential())


# ---------- 写操作（M4） ----------

from bilibili_api import dynamic as sdk_dynamic


async def act_like(bvid: str, on: bool) -> dict[str, Any]:
    return await _video(bvid).like(status=on)


async def act_comment_add(
    oid: str, text: str, root: str | None = None, parent: str | None = None
) -> dict[str, Any]:
    return await sdk_comment.send_comment(
        text,
        int(oid),
        sdk_comment.CommentResourceType.VIDEO,
        root=int(root) if root else None,
        parent=int(parent) if parent else None,
        credential=build_credential(),
    )


async def act_comment_delete(oid: str, rpid: str) -> dict[str, Any]:
    return await sdk_comment.Comment(
        int(oid), sdk_comment.CommentResourceType.VIDEO, int(rpid),
        credential=build_credential(),
    ).delete()


async def act_dynamic_delete(dyn_id: str) -> dict[str, Any]:
    # dyn_id 超过 2^53，必须以字符串传入、在 Python 内转 int
    return await sdk_dynamic.Dynamic(int(dyn_id), credential=build_credential()).delete()


async def act_follow(uid: str, on: bool) -> dict[str, Any]:
    relation = (
        sdk_user.RelationType.SUBSCRIBE if on else sdk_user.RelationType.UNSUBSCRIBE
    )
    return await sdk_user.User(int(uid), credential=build_credential()).modify_relation(relation)


async def act_coin(bvid: str, num: int, like: bool) -> dict[str, Any]:
    return await _video(bvid).pay_coin(num=num, like=like)


async def act_triple(bvid: str) -> dict[str, Any]:
    return await _video(bvid).triple()


# ---------- 收藏 ----------


async def fetch_favorite_folders(uid: str, bvid: str | None = None) -> dict[str, Any]:
    video = _video(bvid) if bvid else None
    return await favorite_list.get_video_favorite_list(
        int(uid), video=video, credential=build_credential()
    )


async def act_set_favorite(
    bvid: str, *, add: list[int] | None = None, delete: list[int] | None = None
) -> dict[str, Any]:
    return await _video(bvid).set_favorite(
        add_media_ids=add or [], del_media_ids=delete or []
    )


# ---------- 私信 ----------


async def fetch_dm_sessions(session_type: int = 4) -> dict[str, Any]:
    return await sdk_session.get_sessions(build_credential(), session_type=session_type)


async def fetch_dm_messages(uid: str, begin_seqno: int = 0) -> dict[str, Any]:
    return await sdk_session.fetch_session_msgs(
        int(uid), build_credential(), begin_seqno=begin_seqno
    )


async def act_dm_send(uid: str, text: str) -> dict[str, Any]:
    return await sdk_session.send_msg(
        build_credential(),
        receiver_id=int(uid),
        msg_type=sdk_session.EventType.TEXT,
        content=text,
    )


async def act_favorite_folder_create(
    title: str, intro: str = "", private: bool = False
) -> dict[str, Any]:
    return await favorite_list.create_video_favorite_list(
        title, introduction=intro, private=private, credential=build_credential()
    )


async def act_favorite_folder_delete(media_ids: list[int]) -> dict[str, Any]:
    return await favorite_list.delete_video_favorite_list(
        media_ids, credential=build_credential()
    )


async def act_favorite_move(from_media_id: str, to_media_id: str, aids: list[int]) -> dict[str, Any]:
    return await favorite_list.move_video_favorite_list_content(
        int(from_media_id), int(to_media_id), aids, credential=build_credential()
    )
