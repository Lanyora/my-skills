"""写操作服务层：内容校验、出站脱敏、本地限频、幂等、通道选择、回读核对。

设计要点：

* **默认不真发**：只有 ``confirm=True``（CLI 的 ``--confirm``）且有凭据才会调用通道；
  其余情况返回预览或结构化错误。
* **出站脱敏**：评论 / 主题帖在发出前过 :func:`tieba_cli.guard.assert_outbound`，
  命中的直接 ``OUTBOUND_BLOCKED`` —— 发出去就撤不回，宁可报错。
* 串行：进程内 ``asyncio.Lock``，同一时刻只有一个写请求。
* 本地限频先挡一道（评论 10s/30 每小时，点赞 2s/60 每小时，主题帖 30s/6 每小时）。
* 幂等：``action + target + 内容`` 的 hash 在 60s 窗口内命中时直接返回上次结果。
* **回执不确定 ≠ 失败**：通道返回 ``unknown`` 时回读楼层/列表定位；定位不到报
  ``RESULT_UNKNOWN``，**绝不换通道重发**。
* 凭据只取用不落日志；打码由 :mod:`tieba_cli.creds` 负责。
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..config import Settings
from ..creds import Credentials, CredentialsStore
from ..errors import (
    CHANNEL_UNAVAILABLE,
    CONTENT_REJECTED,
    FORUM_NOT_FOUND,
    INVALID_ARGUMENT,
    NOT_AUTHOR,
    RATE_LIMITED,
    RESULT_UNKNOWN,
    ToolError,
    cred_missing,
)
from ..gateway.bduss import BdussChannel
from ..breaker import BreakerStore
from ..gateway.claw import ClawClient
from ..guard import assert_outbound
from ..render_act import (
    render_comment_preview,
    render_comment_result,
    render_delete_preview,
    render_delete_result,
    render_favorite_result,
    render_follow_result,
    render_sign_result,
    render_like_preview,
    render_like_result,
    render_post_preview,
    render_post_result,
)
from ..target import parse_tid, post_url, thread_url

MAX_COMMENT_CHARS = 1000
MAX_TITLE_CHARS = 60
MAX_POST_CHARS = 2000
#: 同内容幂等窗口（秒）。
IDEMPOTENT_WINDOW = 60.0
#: 回读核对的尝试次数与间隔。
READBACK_ATTEMPTS = 2
READBACK_DELAY = 1.2
_HOUR = 3600.0


@dataclass(frozen=True, slots=True)
class LimitPolicy:
    """本地令牌桶参数。"""

    interval: float
    per_hour: int


COMMENT_POLICY = LimitPolicy(interval=10.0, per_hour=30)
LIKE_POLICY = LimitPolicy(interval=2.0, per_hour=60)
#: 发主题帖比回帖更克制：吧规要求「一事一帖」，而且新帖会直接挂在吧首。
POST_POLICY = LimitPolicy(interval=30.0, per_hour=6)
#: 删帖：间隔短一些，但也不要连点。
DELETE_POLICY = LimitPolicy(interval=2.0, per_hour=30)
#: 签到：一天一次，本地不用管太严。
SIGN_POLICY = LimitPolicy(interval=5.0, per_hour=30)
#: 收藏 / 关注：轻操作，防连点即可。
FAVORITE_POLICY = LimitPolicy(interval=2.0, per_hour=60)
FOLLOW_POLICY = LimitPolicy(interval=2.0, per_hour=30)

#: 官方通道禁止 Markdown；这里只做明显标记的拦截，不误伤 ``+3`` / ``#(滑稽)``。
_MARKDOWN_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\*\*[^*\n]+\*\*"), "粗体 **"),
    (re.compile(r"(?<![A-Za-z0-9_])__[^_\n]+__(?![A-Za-z0-9_])"), "粗体 __"),
    (re.compile(r"```"), "代码块"),
    (re.compile(r"`[^`\n]+`"), "行内代码"),
    (re.compile(r"^[ \t]{0,3}#{1,6}[ \t]", re.MULTILINE), "标题 #"),
    (re.compile(r"!\[[^\]\n]*\]\([^)\n]+\)"), "图片"),
    (re.compile(r"(?<!!)\[[^\]\n]+\]\([^)\n]+\)"), "链接"),
    (re.compile(r"^[ \t]*>[ \t]", re.MULTILINE), "引用 >"),
    (re.compile(r"^[ \t]*[-*+][ \t]+\S", re.MULTILINE), "列表"),
    (re.compile(r"^[ \t]*(?:---+|\*\*\*+)[ \t]*$", re.MULTILINE), "分隔线"),
    (re.compile(r"~~[^~\n]+~~"), "删除线 ~~"),
)


def find_markdown(text: str) -> str | None:
    """返回命中的 Markdown 语法标签；没有则 None。"""

    for pattern, label in _MARKDOWN_RULES:
        if pattern.search(text):
            return label
    return None


def _check_text(text: str, *, label: str, max_chars: int) -> str:
    content = (text or "").strip()
    if not content:
        raise ToolError(CONTENT_REJECTED, f"{label}不能为空", retryable=False)
    if len(content) > max_chars:
        raise ToolError(
            CONTENT_REJECTED,
            f"{label} {len(content)} 字符，超过上限 {max_chars}",
            retryable=False,
            details={"length": len(content), "max": max_chars},
        )
    hit = find_markdown(content)
    if hit:
        raise ToolError(
            CONTENT_REJECTED,
            f"{label}不允许 Markdown（检测到{hit}）；请改成纯文本",
            retryable=False,
            details={"markdown": hit},
        )
    return content


def validate_comment(text: str) -> str:
    """校验评论内容，返回去掉首尾空白后的文本。"""

    return _check_text(text, label="评论内容", max_chars=MAX_COMMENT_CHARS)


def validate_title(text: str) -> str:
    """校验主题帖标题（贴吧标题上限 60 字符）。"""

    return _check_text(text, label="标题", max_chars=MAX_TITLE_CHARS)


def validate_post(text: str) -> str:
    """校验主题帖正文。"""

    return _check_text(text, label="正文", max_chars=MAX_POST_CHARS)


def normalize_text(text: str) -> str:
    """回读比对用：去掉所有空白。"""

    return re.sub(r"\s+", "", text or "")


@dataclass
class _LimitState:
    """单个动作的本地限频状态。"""

    last_at: float | None = None
    hits: deque[float] = field(default_factory=deque)

    def _prune(self, now: float) -> None:
        while self.hits and self.hits[0] <= now - _HOUR:
            self.hits.popleft()

    def snapshot(self, now: float, policy: LimitPolicy) -> dict[str, Any]:
        self._prune(now)
        used = len(self.hits)
        wait = 0.0 if self.last_at is None else max(0.0, policy.interval - (now - self.last_at))
        return {
            "limit_per_hour": policy.per_hour,
            "used_last_hour": used,
            "remaining": max(0, policy.per_hour - used),
            "min_interval": policy.interval,
            "next_allowed_in": round(wait, 1),
        }

    def check(self, now: float, policy: LimitPolicy) -> None:
        self._prune(now)
        if len(self.hits) >= policy.per_hour:
            retry_after = int(math.ceil(self.hits[0] + _HOUR - now)) if self.hits else int(_HOUR)
            raise ToolError(
                RATE_LIMITED,
                f"本地限频：每小时最多 {policy.per_hour} 次，请 {max(1, retry_after)}s 后再试",
                retryable=True,
                details={"retry_after": max(1, retry_after), "scope": "hour"},
            )
        if self.last_at is not None:
            wait = policy.interval - (now - self.last_at)
            if wait > 0:
                raise ToolError(
                    RATE_LIMITED,
                    f"本地限频：两次操作至少间隔 {policy.interval:.0f}s，请 {math.ceil(wait)}s 后再试",
                    retryable=True,
                    details={"retry_after": max(1, math.ceil(wait)), "scope": "interval"},
                )

    def record(self, now: float) -> None:
        self.last_at = now
        self.hits.append(now)


class ActService:
    """发评论 / 点赞 / 发主题帖的统一服务层。"""

    def __init__(
        self,
        store: CredentialsStore,
        settings: Settings | None = None,
        gateway: Any | None = None,
        claw_factory: Callable[[str], Any] | None = None,
        bduss_factory: Callable[[str, str], Any] | None = None,
        clock: Callable[[], float] | None = None,
        breaker: BreakerStore | None = None,
        sleep: Callable[[float], Any] | None = None,
    ) -> None:
        self.store = store
        self.settings = settings or Settings.from_env()
        self.gateway = gateway
        self.breaker = breaker
        self._claw_factory = claw_factory or self._default_claw_factory
        self._bduss_factory = bduss_factory or self._default_bduss_factory
        self._clock = clock or time.monotonic
        self._sleep = sleep or asyncio.sleep
        self._lock = asyncio.Lock()
        self._comment_state = _LimitState()
        self._like_state = _LimitState()
        self._post_state = _LimitState()
        self._delete_state = _LimitState()
        self._sign_state = _LimitState()
        self._favorite_state = _LimitState()
        self._follow_state = _LimitState()
        self._recent: dict[str, tuple[float, dict[str, Any]]] = {}
        self._forum_cache: dict[str, tuple[str, int]] = {}

    def _default_claw_factory(self, token: str) -> ClawClient:
        return ClawClient(token, timeout=self.settings.http_timeout)

    def _default_bduss_factory(self, bduss: str, stoken: str) -> BdussChannel:
        return BdussChannel(
            bduss, stoken, timeout=self.settings.http_timeout, breaker=self.breaker
        )

    async def _forum_context(self, tid: int) -> tuple[str, int]:
        """取 tid 所在吧的 (kw, fid)，BDUSS 网页端回帖需要。"""

        if self.gateway is None:
            return "", 0
        detail = await self.gateway.thread(tid, page=1, floors=1, comments=0)
        kw = str(getattr(detail, "fname", "") or "")
        if not kw:
            return "", 0
        cached = self._forum_cache.get(kw)
        if cached:
            return cached
        page = await self.gateway.forum_threads(kw, "latest", 1, 1)
        forum = getattr(page, "forum", None)
        fid = int(getattr(forum, "fid", 0) or 0)
        self._forum_cache[kw] = (kw, fid)
        return kw, fid

    async def _forum_fid(self, kw: str) -> int:
        cached = self._forum_cache.get(kw)
        if cached:
            return cached[1]
        if self.gateway is None:
            return 0
        page = await self.gateway.forum_threads(kw, "latest", 1, 1)
        forum = getattr(page, "forum", None)
        fid = int(getattr(forum, "fid", 0) or 0)
        if fid:
            self._forum_cache[kw] = (kw, fid)
        return fid

    def _precheck(self) -> None:
        """熔断中直接拒绝，别让请求打出去。"""

        if self.breaker is not None:
            self.breaker.check()

    # ------------------------------------------------------------ 回读核对

    async def _readback_post_id(self, tid: int, content: str, uid: int, nick: str) -> int:
        """回读该帖最后两页，按 (作者, 正文) 唯一定位刚发的楼层；找不到给 0。"""

        if self.gateway is None:
            return 0
        target = normalize_text(content)
        if not target:
            return 0
        for attempt in range(READBACK_ATTEMPTS):
            if attempt:
                await self._sleep(READBACK_DELAY)
            try:
                first = await self.gateway.thread(tid, page=1, floors=30, comments=0)
            except ToolError:
                continue
            total = int(getattr(first, "total_page", 1) or 1)
            pages = sorted({1, total})
            hits: dict[int, Any] = {}
            for page in pages:
                try:
                    detail = first if page == 1 else await self.gateway.thread(
                        tid, page=page, floors=30, comments=0
                    )
                except ToolError:
                    continue
                for floor in getattr(detail, "floors", []) or []:
                    if normalize_text(getattr(floor, "text", "")) != target:
                        continue
                    if uid and int(getattr(floor, "author_id", 0) or 0) == uid:
                        hits[int(getattr(floor, "pid", 0) or 0)] = floor
                    elif not uid and nick and getattr(floor, "author", "") == nick:
                        hits[int(getattr(floor, "pid", 0) or 0)] = floor
            ids = [pid for pid in hits if pid]
            if len(ids) == 1:
                return ids[0]
            if len(ids) > 1:
                return 0
        return 0

    async def _readback_tid(self, forum: str, title: str, uid: int, nick: str) -> int:
        """回读吧首页，按 (作者, 标题) 唯一定位刚发的主题帖；找不到给 0。"""

        if self.gateway is None:
            return 0
        target = normalize_text(title)
        for attempt in range(READBACK_ATTEMPTS):
            if attempt:
                await self._sleep(READBACK_DELAY)
            try:
                page = await self.gateway.forum_threads(forum, "latest", 1, 30)
            except ToolError:
                continue
            hits = {
                int(getattr(row, "tid", 0) or 0)
                for row in getattr(page, "threads", []) or []
                if normalize_text(getattr(row, "title", "")) == target
                and (
                    (uid and int(getattr(row, "author_id", 0) or 0) == uid)
                    or (not uid and nick and getattr(row, "author", "") == nick)
                )
            }
            ids = [tid for tid in hits if tid]
            if len(ids) == 1:
                return ids[0]
            if len(ids) > 1:
                return 0
        return 0

    @staticmethod
    def _unknown(what: str, draft: str, channel: str, **extra: Any) -> ToolError:
        details = {
            "channel": channel,
            "draft": draft,
            "hint": "回执给了成功码但没有新 id，回读也没能唯一定位。可能已发出：先去看一眼，不要直接重发。",
        }
        details.update(extra)
        return ToolError(
            RESULT_UNKNOWN,
            f"{what}结果无法确认（可能已发出），未重发；请先核对是否已经存在",
            retryable=False,
            details=details,
        )

    # ------------------------------------------------------------ 公共入口

    async def comment(self, target: str, text: str, confirm: bool = False) -> str:
        tid = parse_tid(target)
        content = validate_comment(text)
        channel, creds = self._pick_channel("comment")
        assert_outbound(content, creds.secrets, field="评论")
        if not confirm:
            title = await self._thread_title(tid)
            return render_comment_preview(
                tid=tid,
                title=title,
                text=content,
                channel=channel,
                rate=self._comment_state.snapshot(self._clock(), COMMENT_POLICY),
            )

        if channel == "missing":
            raise cred_missing("claw")

        key = self._key("comment", tid, content)
        cached = self._cache_get(key)
        if cached is not None:
            return render_comment_result(**cached, idempotent=True)

        async with self._lock:
            cached = self._cache_get(key)
            if cached is not None:
                return render_comment_result(**cached, idempotent=True)
            self._comment_state.check(self._clock(), COMMENT_POLICY)
            self._precheck()

            uid = 0
            nick = ""
            if channel == "bduss":
                kw, fid = await self._forum_context(tid)
                channel_client = self._bduss_factory(creds.bduss, creds.stoken)
                try:
                    result = await channel_client.add_post(tid, content, kw=kw, fid=fid)
                finally:
                    await channel_client.close()
                uid = int(getattr(result, "uid", 0) or 0)
            else:
                channel_client = self._claw_factory(creds.tb_token)
                try:
                    result = await channel_client.add_post(tid, content)
                finally:
                    await channel_client.close()

            self._comment_state.record(self._clock())

            pid = int(getattr(result, "post_id", 0) or 0)
            verified_by = "receipt"
            if not pid and getattr(result, "unknown", False):
                pid = await self._readback_post_id(tid, content, uid, nick)
                if not pid:
                    raise self._unknown("评论", content, channel, tid=tid)
                verified_by = "readback"

            payload = {
                "tid": tid,
                "pid": pid,
                "url": post_url(tid, pid) if pid else thread_url(tid),
                "channel": channel,
                "text": content[:80],
                "verified_by": verified_by,
            }
            self._cache_put(key, payload)
            return render_comment_result(**payload, idempotent=False)

    async def post(self, forum: str, title: str, content: str, confirm: bool = False) -> str:
        """发主题帖。只有 BDUSS 通道；新帖会直接挂在吧首，限频比回帖更严。"""

        kw = (forum or "").strip()
        if not kw:
            raise ToolError(INVALID_ARGUMENT, "forum 不能为空", retryable=False)
        head = validate_title(title)
        body = validate_post(content)
        channel, creds = self._pick_channel("post")
        assert_outbound(head, creds.secrets, field="标题")
        assert_outbound(body, creds.secrets, field="正文")
        if channel != "bduss":
            if not confirm:
                return render_post_preview(
                    forum=kw,
                    title=head,
                    content=body,
                    channel="missing" if channel == "missing" else channel,
                    rate=self._post_state.snapshot(self._clock(), POST_POLICY),
                )
            raise ToolError(
                "CHANNEL_UNAVAILABLE",
                "发主题帖目前只有 BDUSS 通道，请先用 `tieba auth import --bduss <BDUSS>` 导入 bduss",
                retryable=False,
                details={"channel": channel},
            )
        if not confirm:
            return render_post_preview(
                forum=kw,
                title=head,
                content=body,
                channel=channel,
                rate=self._post_state.snapshot(self._clock(), POST_POLICY),
            )

        key = self._key("post", 0, f"{kw}|{head}|{body}")
        cached = self._cache_get(key)
        if cached is not None:
            return render_post_result(**cached, idempotent=True)

        async with self._lock:
            cached = self._cache_get(key)
            if cached is not None:
                return render_post_result(**cached, idempotent=True)
            self._post_state.check(self._clock(), POST_POLICY)
            self._precheck()

            fid = await self._forum_fid(kw)
            if not fid:
                raise ToolError(
                    "FORUM_NOT_FOUND",
                    f"拿不到吧 {kw!r} 的 fid，无法发主题帖",
                    retryable=False,
                )
            channel_client = self._bduss_factory(creds.bduss, creds.stoken)
            try:
                result = await channel_client.add_thread(
                    bar=kw, forum_id=fid, title=head, content=body
                )
            finally:
                await channel_client.close()

            self._post_state.record(self._clock())

            tid = int(getattr(result, "thread_id", 0) or 0)
            pid = int(getattr(result, "post_id", 0) or 0)
            uid = int(getattr(result, "uid", 0) or 0)
            verified_by = "receipt"
            if not pid and getattr(result, "unknown", False):
                tid = await self._readback_tid(kw, head, uid, "")
                if not tid:
                    raise self._unknown("发主题帖", f"{head}\n\n{body}", "bduss", forum=kw)
                verified_by = "readback"

            payload = {
                "forum": kw,
                "tid": tid,
                "pid": pid,
                "title": head,
                "channel": "bduss",
                "verified_by": verified_by,
            }
            self._cache_put(key, payload)
            return render_post_result(**payload, idempotent=False)

    async def like(self, target: str, op: str = "like", confirm: bool = False) -> str:
        tid = parse_tid(target)
        if op not in {"like", "unlike"}:
            raise ToolError(INVALID_ARGUMENT, f"op 只支持 like/unlike，收到 {op!r}", retryable=False)
        channel, creds = self._pick_channel("like")
        if not confirm:
            title = await self._thread_title(tid)
            return render_like_preview(
                tid=tid,
                title=title,
                op=op,
                channel=channel,
                rate=self._like_state.snapshot(self._clock(), LIKE_POLICY),
            )

        if channel == "missing":
            raise cred_missing("claw")

        key = self._key("like", tid, op)
        cached = self._cache_get(key)
        if cached is not None:
            return render_like_result(**cached, idempotent=True)

        async with self._lock:
            cached = self._cache_get(key)
            if cached is not None:
                return render_like_result(**cached, idempotent=True)
            self._like_state.check(self._clock(), LIKE_POLICY)
            self._precheck()

            if channel == "bduss":
                channel_client = self._bduss_factory(creds.bduss, creds.stoken)
                try:
                    await channel_client.op_agree(tid, op_type=0 if op == "like" else 1)
                finally:
                    await channel_client.close()
            else:
                channel_client = self._claw_factory(creds.tb_token)
                try:
                    await channel_client.op_agree(tid, obj_type=3, op_type=0 if op == "like" else 1)
                finally:
                    await channel_client.close()

            self._like_state.record(self._clock())
            payload = {
                "tid": tid,
                "op": op,
                "status": "liked" if op == "like" else "unliked",
                "channel": channel,
            }
            self._cache_put(key, payload)
            return render_like_result(**payload, idempotent=False)

    async def delete(
        self,
        target: str,
        kind: str = "thread",
        pid: int = 0,
        confirm: bool = False,
    ) -> str:
        """删自己的主题帖或楼层。

        安全性：**只删本账号发的**。删别人（哪怕账号是吧务）一律 ``NOT_AUTHOR``，
        避免一次手滑毁掉别人的东西。删完会回读确认，不信回执。
        """

        tid = parse_tid(target)
        if kind not in {"thread", "post"}:
            raise ToolError(INVALID_ARGUMENT, f"kind 只支持 thread/post，收到 {kind!r}", retryable=False)
        if kind == "post" and not pid:
            raise ToolError(INVALID_ARGUMENT, "kind=post 时必须给 pid（楼层 id）", retryable=False)

        creds = self.store.load()
        channel = "bduss" if creds.bduss_ready else "missing"
        if self.gateway is None:
            raise ToolError("INTERNAL_ERROR", "Gateway 未初始化，无法核对帖子归属", retryable=False)

        detail = await self.gateway.thread(tid, page=1, floors=30, comments=0)
        title = str(getattr(detail, "title", "") or "")
        kw = str(getattr(detail, "fname", "") or "")

        if kind == "thread":
            author_id = int(getattr(detail, "author_id", 0) or 0)
            summary = f"整帖「{title}」"
            floor_no = 0
            preview_text = str(getattr(detail, "content", "") or "")[:120]
        else:
            floor = next(
                (row for row in (getattr(detail, "floors", None) or []) if int(row.pid) == int(pid)),
                None,
            )
            if floor is None:
                raise ToolError(
                    INVALID_ARGUMENT,
                    "这一层不在第 1 页；目前只支持删首页楼层（后面的页暂不支持）",
                    retryable=False,
                    details={"tid": tid, "pid": pid},
                )
            author_id = int(getattr(floor, "author_id", 0) or 0)
            floor_no = int(getattr(floor, "floor", 0) or 0)
            summary = f"第 {floor_no} 楼"
            preview_text = str(getattr(floor, "text", "") or "")[:120]

        if not confirm:
            return render_delete_preview(
                tid=tid,
                kind=kind,
                pid=int(pid),
                title=title,
                forum=kw,
                floor=floor_no,
                author_id=author_id,
                text=preview_text,
                channel=channel,
                rate=self._delete_state.snapshot(self._clock(), DELETE_POLICY),
            )

        if channel != "bduss":
            raise ToolError(
                CHANNEL_UNAVAILABLE,
                "删帖需要 bduss（网页/App 登录态），请先用 `tieba auth import` 导入",
                retryable=False,
                details={"channel": channel},
            )

        fid = await self._forum_fid(kw) if kw else 0
        if not fid:
            raise ToolError("FORUM_NOT_FOUND", f"拿不到吧 {kw!r} 的 fid，无法删帖", retryable=False)

        channel_client = self._bduss_factory(creds.bduss, creds.stoken)
        try:
            uid = int(await channel_client.identity() or 0)
            if not uid or author_id != uid:
                raise ToolError(
                    NOT_AUTHOR,
                    f"这{'帖' if kind == 'thread' else '层'}不是你发的（作者 uid={author_id or '未知'}，"
                    f"当前账号 uid={uid or '未知'}）；本版本只支持删自己的内容",
                    retryable=False,
                    details={"author_id": author_id, "self_uid": uid, "tid": tid, "pid": pid},
                )
            self._delete_state.check(self._clock(), DELETE_POLICY)
            self._precheck()
            if kind == "thread":
                await channel_client.delete_thread(tid, fid=fid)
            else:
                await channel_client.delete_post(tid, fid=fid, pid=pid)
        finally:
            await channel_client.close()

        self._delete_state.record(self._clock())
        verified = await self._verify_deleted(tid, kind, pid)
        return render_delete_result(
            tid=tid,
            kind=kind,
            pid=int(pid),
            title=title,
            forum=kw,
            floor=floor_no,
            channel=channel,
            verified=verified,
        )

    async def _verify_deleted(self, tid: int, kind: str, pid: int) -> bool:
        """回读确认真的删掉了：整帖应当读不到，楼层应当从列表里消失。"""

        if self.gateway is None:
            return False
        for attempt in range(3):
            if attempt:
                await self._sleep(1.5)
            try:
                detail = await self.gateway.thread(tid, page=1, floors=30, comments=0)
            except ToolError:
                return kind == "thread"
            if kind == "thread":
                if not str(getattr(detail, "title", "") or "").strip():
                    return True
                continue
            if not any(int(row.pid) == int(pid) for row in (getattr(detail, "floors", None) or [])):
                return True
        return False

    # ------------------------------------------------------------ 内部辅助

    async def favorite(self, target: str, op: str = "collect", confirm: bool = False) -> str:
        """收藏 / 取消收藏主题帖（收藏的是主楼）。"""

        tid = parse_tid(target)
        if op not in {"collect", "uncollect"}:
            raise ToolError(INVALID_ARGUMENT, f"op 只支持 collect/uncollect，收到 {op!r}", retryable=False)
        creds = self.store.load()
        channel = "bduss" if creds.bduss_ready else "missing"
        if self.gateway is None:
            raise ToolError("INTERNAL_ERROR", "Gateway 未初始化，读不到主楼 pid", retryable=False)

        detail = await self.gateway.thread(tid, page=1, floors=5, comments=0)
        title = str(getattr(detail, "title", "") or "")
        kw = str(getattr(detail, "fname", "") or "")
        main = getattr(detail, "main_floor", None)
        pid = int(getattr(main, "pid", 0) or 0)
        if not pid:
            raise ToolError(THREAD_UNAVAILABLE, "读不到主楼 pid，无法收藏", retryable=False)

        if not confirm:
            return render_favorite_result(
                tid=tid, title=title, pid=pid, op=op, channel=channel, preview=True,
                rate=self._favorite_state.snapshot(self._clock(), FAVORITE_POLICY),
            )
        if channel != "bduss":
            raise ToolError(CHANNEL_UNAVAILABLE, "收藏需要 bduss", retryable=False, details={"channel": channel})

        async with self._lock:
            self._favorite_state.check(self._clock(), FAVORITE_POLICY)
            self._precheck()
            channel_client = self._bduss_factory(creds.bduss, creds.stoken)
            try:
                if op == "collect":
                    await channel_client.store_post(tid, pid, status=1)
                else:
                    # 取消收藏走独立接口 rmstore_pc，参数是 fid/tid/uid，没有 pid
                    fid = await self._forum_fid(kw) if kw else 0
                    uid = int(await channel_client.identity() or 0)
                    if not fid or not uid:
                        raise ToolError(
                            "INTERNAL_ERROR",
                            "取消收藏需要 fid 与自己的 uid，这次没取到",
                            retryable=False,
                            details={"fid": fid, "uid": uid},
                        )
                    await channel_client.unstore_post(tid, fid=fid, uid=uid)
            finally:
                await channel_client.close()
            self._favorite_state.record(self._clock())
            return render_favorite_result(
                tid=tid, title=title, pid=pid, op=op, channel=channel, preview=False,
                rate=self._favorite_state.snapshot(self._clock(), FAVORITE_POLICY),
            )

    async def follow(self, forum: str, op: str = "follow", confirm: bool = False) -> str:
        """关注 / 取关吧。关注状态可以从服务端列表回读，所以能真核对。"""

        kw = (forum or "").strip()
        if not kw:
            raise ToolError(INVALID_ARGUMENT, "forum 不能为空", retryable=False)
        if op not in {"follow", "unfollow"}:
            raise ToolError(INVALID_ARGUMENT, f"op 只支持 follow/unfollow，收到 {op!r}", retryable=False)
        creds = self.store.load()
        channel = "bduss" if creds.bduss_ready else "missing"

        if not confirm:
            return render_follow_result(
                forum=kw, op=op, channel=channel, preview=True,
                rate=self._follow_state.snapshot(self._clock(), FOLLOW_POLICY),
            )
        if channel != "bduss":
            raise ToolError(CHANNEL_UNAVAILABLE, "关注需要 bduss", retryable=False, details={"channel": channel})

        fid = await self._forum_fid(kw)
        if not fid:
            raise ToolError(FORUM_NOT_FOUND, f"拿不到吧 {kw!r} 的 fid", retryable=False)

        async with self._lock:
            self._follow_state.check(self._clock(), FOLLOW_POLICY)
            self._precheck()
            channel_client = self._bduss_factory(creds.bduss, creds.stoken)
            try:
                await channel_client.follow_forum(kw, forum_id=fid, follow=op == "follow")
                forums = await channel_client.followed_forums()
            finally:
                await channel_client.close()
            self._follow_state.record(self._clock())
            present = kw in forums
            verified = present if op == "follow" else not present
            return render_follow_result(
                forum=kw, op=op, channel=channel, preview=False, verified=verified,
                total=len(forums),
                rate=self._follow_state.snapshot(self._clock(), FOLLOW_POLICY),
            )

    async def sign(self, forum: str, confirm: bool = False) -> str:
        """吧签到。一天一次，重复签到不是错误。"""

        kw = (forum or "").strip()
        if not kw:
            raise ToolError(INVALID_ARGUMENT, "forum 不能为空", retryable=False)
        creds = self.store.load()
        channel = "bduss" if creds.bduss_ready else "missing"
        if not confirm:
            return render_sign_result(
                forum=kw,
                channel=channel,
                preview=True,
                rate=self._sign_state.snapshot(self._clock(), SIGN_POLICY),
            )
        if channel != "bduss":
            raise ToolError(
                CHANNEL_UNAVAILABLE,
                "签到需要 bduss，请先用 `tieba auth import` 导入",
                retryable=False,
                details={"channel": channel},
            )

        async with self._lock:
            self._sign_state.check(self._clock(), SIGN_POLICY)
            self._precheck()
            channel_client = self._bduss_factory(creds.bduss, creds.stoken)
            try:
                result = await channel_client.sign_forum(kw)
            finally:
                await channel_client.close()
            self._sign_state.record(self._clock())
            return render_sign_result(
                forum=kw,
                channel=channel,
                preview=False,
                signed=bool(result.get("signed")),
                already=bool(result.get("already")),
                bonus=int(result.get("bonus") or 0),
                days=int(result.get("days") or 0),
                rate=self._sign_state.snapshot(self._clock(), SIGN_POLICY),
            )

    def _pick_channel(self, kind: str) -> tuple[str, Credentials]:
        """按 preferred 顺序挑通道；没有可用凭据返回 ``missing``。"""

        creds = self.store.load()
        preferred = creds.preferred.get(kind, "claw")
        order = [preferred] + [name for name in ("bduss", "claw") if name != preferred]
        for name in order:
            if name == "claw" and creds.claw_ready:
                return "claw", creds
            if name == "bduss" and creds.bduss_ready:
                return "bduss", creds
        return "missing", creds

    async def _thread_title(self, tid: int) -> str:
        """预览用标题：只读，失败不影响预览。"""

        if self.gateway is None:
            return ""
        try:
            detail = await self.gateway.thread(tid, page=1, floors=2, comments=0)
            return getattr(detail, "title", "") or ""
        except Exception:  # noqa: BLE001 - 预览不应因读失败而失败
            return ""

    @staticmethod
    def _key(action: str, tid: int, content: str) -> str:
        raw = f"{action}|{tid}|{content}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _cache_get(self, key: str) -> dict[str, Any] | None:
        item = self._recent.get(key)
        if item is None:
            return None
        expires, payload = item
        if expires <= self._clock():
            self._recent.pop(key, None)
            return None
        return payload

    def _cache_put(self, key: str, payload: dict[str, Any]) -> None:
        now = self._clock()
        for stale in [k for k, (exp, _) in self._recent.items() if exp <= now]:
            self._recent.pop(stale, None)
        self._recent[key] = (now + IDEMPOTENT_WINDOW, payload)


__all__ = [
    "ActService",
    "COMMENT_POLICY",
    "DELETE_POLICY",
    "SIGN_POLICY",
    "FAVORITE_POLICY",
    "FOLLOW_POLICY",
    "LIKE_POLICY",
    "POST_POLICY",
    "LimitPolicy",
    "validate_comment",
    "validate_title",
    "validate_post",
    "normalize_text",
    "find_markdown",
    "MAX_COMMENT_CHARS",
    "MAX_TITLE_CHARS",
    "MAX_POST_CHARS",
    "IDEMPOTENT_WINDOW",
    "BdussChannel",
]
