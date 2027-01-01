"""BDUSS 写通道：回帖、发主题帖、点赞、删帖、签到、收藏与关注。

登录：``POST /c/s/login`` 换 App tbs 与 uid；需要网页 tbs 的 PC 接口另取
``GET /dc/common/tbs``。

接口：

* 回帖 ``/mo/q/apubpost``（表单 + 登录态 Cookie）；
* 发主题帖 ``/c/c/thread/add_pc``（multipart + PC 签名）；
* 收藏 / 取消、关注 / 取关走 PC 表单；点赞、签到、删帖走 App 签名接口。

约定：

* **熔断**：撞到 ``403/412/429``、百度安全验证页，或业务码 ``no ∈ {271, 5}`` 时暂停写通道，
  状态落盘（默认 30 分钟），暂停期内直接 ``RISK_PAUSED``。撞一次就停，重试会刷新熔断。
* **回执不确定 ≠ 失败**：``no=0`` 但没有 ``pid`` 时返回 ``unknown=True``，由服务层回读核对；
  核对不到报 ``RESULT_UNKNOWN``，**绝不换通道重发**。

安全：BDUSS 只出现在 Cookie 与签名表单里；日志 / 返回只允许打码值。
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
from dataclasses import dataclass
from urllib.parse import quote
from typing import Any

import httpx

from ..errors import (
    LOGIN_REQUIRED,
    NETWORK_ERROR,
    RISK_PAUSED,
    THREAD_UNAVAILABLE,
    UPSTREAM_ERROR,
    ToolError,
)
from ..breaker import BreakerStore

LOGGER = logging.getLogger("tieba_cli.bduss")

WEB_BASE = "http://tieba.baidu.com"
APP_BASE = "http://c.tieba.baidu.com"
LOGIN_PATH = "/c/s/login"
ADD_POST_PATH = "/mo/q/apubpost"
ADD_THREAD_PC_PATH = "/c/c/thread/add_pc"
#: PC 网页签名盐，取自官方 pc-common/static/js/base.*.js（公开协议常量）。
PC_SIGN_SALT = "36770b1f34c9bbf2e7d1a99d2b82fa9e"
AGREE_PATH = "/c/c/agree/opAgree"
#: 删主题帖 / 删楼层的 App 接口（形如吧务接口，普通用户删自己的帖也走这里）。
DEL_THREAD_PATH = "/c/c/bawu/delthread"
DEL_POST_PATH = "/c/c/bawu/delpost"
#: 吧签到（一天一次，重复签到时服务端回 sign_bonus_point=0）。
SIGN_PATH = "/c/c/forum/sign"
#: 收藏（PC）：data 是 JSON 数组，status 1=收藏。
STORE_PATH = "/c/c/post/addstore_pc"
#: 取消收藏（PC）：不是 status=0，而是独立接口，用 fid/tid/uid。
RMSTORE_PATH = "/c/c/post/rmstore_pc"
#: 关注 / 取关吧（PC）。
FOLLOW_PC_PATH = "/c/c/forum/like_pc"
UNFOLLOW_PC_PATH = "/c/c/forum/unfavolike_pc"

LOGIN_CLIENT_VERSION = "22.5.1.0"
APP_UA = f"tieba/{LOGIN_CLIENT_VERSION} skin/default"
WEB_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)
SIGN_SALT = "tiebaclient!!!"

_ERRNO_THREAD_GONE = {4, 2004, 2007}
#: 已知业务码的中文含义，拼进错误信息里，省得调用方再去查。
_CODE_HINTS = {
    230020: "标题为空或不合规",
    230274: "吧不存在或没有发帖权限",
    230271: "发帖太频繁，被风控拦截",
    340006: "操作太频繁",
}
#: 需要立刻熔断的业务码：271 = 发帖频率/风控，5 = 需要验证或登录态异常。
_ERRNO_RISK = {271, 5, 230271, 230005}
#: 需要立刻熔断的 HTTP 状态。
_RISK_STATUS = {403, 412, 429}
_CAPTCHA_MARKS = ("百度安全验证", "安全验证")


@dataclass(slots=True)
class BdussResult:
    thread_id: int = 0
    post_id: int = 0
    data: dict[str, Any] | None = None
    #: 回执给了成功码但没有 post_id：可能已发出，待回读核对。
    unknown: bool = False
    #: 登录响应里拿到的自己的 uid（0 表示没解析出来）。
    uid: int = 0


def compute_pc_sign(params: dict[str, str]) -> str:
    """PC 网页签名：排序 ``k=v`` 拼接 + PC 盐，MD5 **小写**（与 App 签名不同）。

    签错会回 ``110001 未知错误``，所以必须对**实际发出的全部字段**签名。
    """

    raw = "".join(f"{key}={params[key]}" for key in sorted(params) if key not in ("sign", "sig"))
    return hashlib.md5((raw + PC_SIGN_SALT).encode("utf-8")).hexdigest()


def compute_sign(params: dict[str, str]) -> str:
    """百度贴吧 App 签名：按 key 排序拼 ``k=v``，追加盐后 MD5 大写。"""

    raw = "".join(f"{key}={params[key]}" for key in sorted(params))
    return hashlib.md5((raw + SIGN_SALT).encode("utf-8")).hexdigest().upper()


def _as_int(value: Any) -> int:
    """尽力把平台返回的 id 转成 int；失败给 0。"""

    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _looks_like_captcha(text: str) -> bool:
    return any(mark in text for mark in _CAPTCHA_MARKS)


class BdussChannel:
    """BDUSS + posting-tbs 的写通道（回帖 / 发主题帖 / 点赞）。"""

    enabled = True

    def __init__(
        self,
        bduss: str = "",
        stoken: str = "",
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 15.0,
        breaker: BreakerStore | None = None,
    ) -> None:
        if not bduss:
            raise ToolError("CRED_MISSING", "BDUSS 通道缺少 bduss", retryable=False)
        self._bduss = bduss
        self._stoken = stoken
        self._transport = transport
        self._timeout = timeout
        self._breaker = breaker
        self._client: httpx.AsyncClient | None = None
        self._uid = 0

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
                trust_env=False,
                follow_redirects=False,
            )
        return self._client

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    # ------------------------------------------------------------ 熔断

    def _precheck(self) -> None:
        if self._breaker is not None:
            self._breaker.check()

    def _trip(self, reason: str, code: int = 0) -> None:
        if self._breaker is None:
            return
        state = self._breaker.trip(reason, code=code)
        LOGGER.warning("贴吧写通道熔断：%s（code=%s，至 %.0f）", reason, code, state.paused_until)

    def _guard_response(self, response: httpx.Response) -> None:
        """HTTP 层面的风控信号：403/412/429 或安全验证页。"""

        if response.status_code in _RISK_STATUS:
            self._trip(f"HTTP {response.status_code}", response.status_code)
            raise ToolError(
                RISK_PAUSED,
                f"贴吧返回 HTTP {response.status_code}（疑似风控），已暂停写通道",
                retryable=True,
                details={"http_status": response.status_code},
            )
        text = ""
        try:
            text = response.text[:2000]
        except Exception:  # noqa: BLE001 - 解码失败不应掩盖状态码判断
            text = ""
        if _looks_like_captcha(text):
            self._trip("百度安全验证", response.status_code)
            raise ToolError(
                RISK_PAUSED,
                "贴吧返回百度安全验证页，已暂停写通道；请先在浏览器里正常处理验证",
                retryable=False,
                details={"http_status": response.status_code, "captcha": True},
            )

    # ------------------------------------------------------------ 登录

    async def _posting_login(self) -> tuple[str, str, int]:
        """换取 posting-tbs、展示名与自己的 uid。"""

        client = await self._get_client()
        form = {"_client_version": LOGIN_CLIENT_VERSION, "bdusstoken": self._bduss}
        form["sign"] = compute_sign(form)
        try:
            response = await client.post(
                APP_BASE + LOGIN_PATH, data=form, headers={"User-Agent": APP_UA}
            )
        except httpx.HTTPError as err:
            raise ToolError(NETWORK_ERROR, f"发布登录失败：{type(err).__name__}", retryable=True) from err
        self._guard_response(response)
        try:
            payload = response.json()
        except ValueError as err:
            raise ToolError(UPSTREAM_ERROR, "发布登录返回非 JSON", retryable=True) from err
        if str(payload.get("error_code", "0")) != "0":
            raise ToolError(
                LOGIN_REQUIRED,
                f"BDUSS 已失效（error_code={payload.get('error_code')}）",
                retryable=False,
                details={"channel": "bduss"},
            )
        tbs = str((payload.get("anti") or {}).get("tbs") or "")
        user = payload.get("user") or {}
        name = str(user.get("name") or "")
        uid = _as_int(user.get("id") or user.get("uid") or user.get("user_id") or payload.get("user_id"))
        if not tbs:
            raise ToolError(UPSTREAM_ERROR, "发布登录未返回 tbs", retryable=True)
        self._uid = uid
        return tbs, name, uid

    # ------------------------------------------------------------ 回帖

    @staticmethod
    def _business_code(payload: dict[str, Any]) -> int:
        """取业务码：优先 ``err_code``（带 2302xx 语义），退回 ``no`` / ``error_code``。"""

        for key in ("err_code", "no", "error_code"):
            value = _as_int(payload.get(key))
            if value:
                return value
        return 0

    @staticmethod
    def _parse(payload: dict[str, Any]) -> dict[str, Any]:
        no = BdussChannel._business_code(payload)
        if no in (0, 200):
            data = payload.get("data")
            return data if isinstance(data, dict) else {}
        message = str(payload.get("error") or payload.get("error_msg") or payload.get("msg") or "")
        hint = _CODE_HINTS.get(no)
        if hint and not message:
            message = hint
        elif hint:
            message = f"{message}（{hint}）"
        if no in _ERRNO_THREAD_GONE:
            raise ToolError(THREAD_UNAVAILABLE, f"帖子不可用（no={no}）", retryable=False, details={"no": no})
        raise ToolError(
            UPSTREAM_ERROR,
            f"贴吧返回 no={no}：{message or '未知错误'}",
            retryable=False,
            details={"no": no, "channel": "bduss"},
        )

    def _guard_payload(self, payload: dict[str, Any]) -> None:
        """业务码层面的风控信号：no ∈ {271, 5}。"""

        no = BdussChannel._business_code(payload)
        if no in _ERRNO_RISK:
            message = str(payload.get("error") or payload.get("error_msg") or payload.get("msg") or "")
            self._trip(f"业务码 no={no} {message}".strip(), no)
            raise ToolError(
                RISK_PAUSED,
                f"贴吧返回 no={no}（发帖频率/验证），已暂停写通道；请等暂停结束再试",
                retryable=True,
                details={"no": no, "message": message},
            )

    async def add_post(
        self,
        thread_id: int,
        content: str,
        *,
        kw: str = "",
        fid: int = 0,
    ) -> BdussResult:
        self._precheck()
        client = await self._get_client()
        tbs, nick, uid = await self._posting_login()
        ts = str(int(time.time() * 1000))
        form = {
            "co": content,
            "_t": ts,
            "tag": "11",
            "upload_img_info": "",
            "fid": str(fid),
            "src": "1",
            "word": kw,
            "tbs": tbs,
            "z": str(int(thread_id)),
            "lp": "6026",
            "nick_name": nick,
            "_BSK": ts,
        }
        headers = {
            "User-Agent": WEB_UA,
            "Origin": WEB_BASE,
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{WEB_BASE}/p/{thread_id}?lp=5028&mo_device=1&is_jingpost=0&pn=1&",
            "Cookie": f"BDUSS={self._bduss}",
        }
        try:
            response = await client.post(
                f"{WEB_BASE}{ADD_POST_PATH}?_t={ts}", data=form, headers=headers, follow_redirects=True
            )
        except httpx.HTTPError as err:
            raise ToolError(NETWORK_ERROR, f"回帖请求失败：{type(err).__name__}", retryable=True) from err
        self._guard_response(response)
        try:
            payload = response.json()
        except ValueError as err:
            raise ToolError(UPSTREAM_ERROR, "回帖返回非 JSON", retryable=True) from err
        self._guard_payload(payload)
        data = self._parse(payload)
        pid = _as_int(data.get("pid") or data.get("post_id"))
        if not pid:
            # 回执说成功但没有 pid：可能落库了也可能没有，交回服务层回读核对。
            return BdussResult(thread_id=int(thread_id), post_id=0, data=data, unknown=True, uid=uid)
        return BdussResult(thread_id=int(thread_id), post_id=pid, data=data, uid=uid)

    # ------------------------------------------------------------ 发主题帖

    async def add_thread(
        self,
        *,
        bar: str,
        forum_id: int,
        title: str,
        content: str,
    ) -> BdussResult:
        """发主题帖：PC 网页接口 ``/c/c/thread/add_pc`` + PC 签名。

        ## 协议（2026-12-05 按浏览器抓包实录）

        PC 客户端发帖走的是 ``POST /c/c/thread/add_pc``，**multipart/form-data**，
        字段 ``kw/fid/title/content/is_hide/is_pictxt/content_statement/ext/
        tab_id/tab_name/is_general_tab/jt/tbs/subapp_type=pc/_client_type=20/sign``，
        其中 ``sign`` 是 PC 签名（见 :func:`compute_pc_sign`），`tbs` 用
        ``GET /dc/common/tbs`` 拿的**网页** tbs（不是 App 登录那份）。

        签名一错就回 ``110001 未知错误``；签名对了才会走到业务校验
        （空标题 = ``230020 标题为空``，吧不存在 = ``230274``）。
        ``jt``/``Acs-Token`` 实测可省。

        回执缺 tid 时按 ``unknown`` 交给上层回读核对。
        """

        self._precheck()
        client = await self._get_client()
        _tbs, nick, uid = await self._posting_login()
        tbs = await self._web_tbs()
        form: dict[str, str] = {
            "kw": bar,
            "fid": str(int(forum_id)),
            "title": title,
            "content": content,
            "is_hide": "0",
            "is_pictxt": "0",
            "content_statement": "",
            "ext": '{"is_hide":"0","needImage":"0","content_statement":""}',
            "tab_id": "",
            "tab_name": "",
            "is_general_tab": "1",
            "tbs": tbs,
            "subapp_type": "pc",
            "_client_type": "20",
        }
        form["sign"] = compute_pc_sign(form)
        headers = {
            "User-Agent": WEB_UA,
            "Origin": WEB_BASE,
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/plain, */*",
            "Referer": f"{WEB_BASE}/f?kw={quote(bar)}",
            "Cookie": f"BDUSS={self._bduss}",
        }
        try:
            response = await client.post(
                WEB_BASE + ADD_THREAD_PC_PATH,
                files={key: (None, value) for key, value in form.items()},
                headers=headers,
                follow_redirects=True,
            )
        except httpx.HTTPError as err:
            raise ToolError(NETWORK_ERROR, f"发主题帖请求失败：{type(err).__name__}", retryable=True) from err
        self._guard_response(response)
        try:
            payload = response.json()
        except ValueError as err:
            raise ToolError(UPSTREAM_ERROR, "发主题帖返回非 JSON", retryable=True) from err
        self._guard_payload(payload)
        data = self._parse(payload)
        thread_id = _as_int(data.get("tid") or data.get("thread_id") or payload.get("tid"))
        post_id = _as_int(data.get("pid") or data.get("post_id") or payload.get("pid"))
        if not thread_id:
            return BdussResult(thread_id=0, post_id=post_id, data=data, unknown=True, uid=uid)
        return BdussResult(thread_id=thread_id, post_id=post_id, data=data, uid=uid)

    async def _web_tbs(self) -> str:
        """网页 tbs：``GET /dc/common/tbs``（http 下才会返回 ``is_login=1``）。"""

        client = await self._get_client()
        try:
            response = await client.get(
                WEB_BASE + "/dc/common/tbs",
                headers={"User-Agent": WEB_UA, "Cookie": f"BDUSS={self._bduss}"},
                follow_redirects=True,
            )
        except httpx.HTTPError as err:
            raise ToolError(NETWORK_ERROR, f"取网页 tbs 失败：{type(err).__name__}", retryable=True) from err
        self._guard_response(response)
        try:
            payload = response.json()
        except ValueError as err:
            raise ToolError(UPSTREAM_ERROR, "网页 tbs 返回非 JSON", retryable=True) from err
        tbs = str(payload.get("tbs") or "")
        if not tbs or str(payload.get("is_login")) != "1":
            raise ToolError(
                LOGIN_REQUIRED,
                f"网页登录态不可用（is_login={payload.get('is_login')}），无法发主题帖",
                retryable=False,
                details={"channel": "bduss_web"},
            )
        return tbs

    # ------------------------------------------------------------ 点赞

    async def op_agree(self, thread_id: int, *, op_type: int = 0, **kwargs: Any) -> BdussResult:
        """主帖点赞 / 取消（``op_type`` 0=赞 1=取消），签名 App 接口。"""

        self._precheck()
        client = await self._get_client()
        tbs, _nick, _uid = await self._posting_login()
        form = {
            "BDUSS": self._bduss,
            "_client_version": "12.64.1.1",
            "agree_type": "2",
            "cuid": "baidutiebaapp" + secrets.token_hex(8),
            "obj_type": "3",
            "op_type": str(int(op_type)),
            "post_id": "0",
            "tbs": tbs,
            "thread_id": str(int(thread_id)),
        }
        form["sign"] = compute_sign(form)
        try:
            response = await client.post(
                APP_BASE + AGREE_PATH,
                data=form,
                headers={"User-Agent": "tieba/12.64.1.1", "Pragma": "no-cache"},
                follow_redirects=True,
            )
        except httpx.HTTPError as err:
            raise ToolError(NETWORK_ERROR, f"点赞请求失败：{type(err).__name__}", retryable=True) from err
        self._guard_response(response)
        try:
            payload = response.json()
        except ValueError as err:
            raise ToolError(UPSTREAM_ERROR, "点赞返回非 JSON", retryable=True) from err
        self._guard_payload(payload)
        code = str(payload.get("error_code") or payload.get("no") or "0")
        if code not in ("0", "200"):
            raise ToolError(
                UPSTREAM_ERROR,
                f"点赞失败（error_code={code}）：{payload.get('error_msg') or ''}",
                retryable=False,
                details={"channel": "bduss", "error_code": code},
            )
        return BdussResult(thread_id=int(thread_id), data=payload)

    # ------------------------------------------------------------ 收藏 / 关注

    async def store_post(self, thread_id: int, post_id: int, *, status: int = 1) -> dict[str, Any]:
        """收藏 / 取消收藏主题帖：``POST /c/c/post/addstore_pc``。

        ``status=1`` 收藏、``status=0`` 取消（两者都幂等，重复调用同样回成功）。
        ``data`` 字段是一个 JSON 数组，可以带多条。
        """

        self._precheck()
        client = await self._get_client()
        tbs = await self._web_tbs()
        payload = json.dumps(
            [{"pid": int(post_id), "tid": int(thread_id), "status": int(status)}],
            separators=(",", ":"),
        )
        form = {
            "data": payload,
            "tbs": tbs,
            "subapp_type": "pc",
            "_client_type": "20",
        }
        form["sign"] = compute_pc_sign(form)
        try:
            response = await client.post(
                WEB_BASE + STORE_PATH,
                data=form,
                headers={
                    "User-Agent": WEB_UA,
                    "Cookie": f"BDUSS={self._bduss}",
                    "Origin": WEB_BASE,
                    "Referer": f"{WEB_BASE}/p/{thread_id}?fr=personpage",
                    "X-Requested-With": "XMLHttpRequest",
                    "Accept": "application/json, text/plain, */*",
                },
                follow_redirects=True,
            )
        except httpx.HTTPError as err:
            raise ToolError(NETWORK_ERROR, f"收藏请求失败：{type(err).__name__}", retryable=True) from err
        self._guard_response(response)
        try:
            body = response.json()
        except ValueError as err:
            raise ToolError(UPSTREAM_ERROR, "收藏返回非 JSON", retryable=True) from err
        self._guard_payload(body)
        self._parse(body)
        return body

    async def unstore_post(self, thread_id: int, *, fid: int, uid: int) -> dict[str, Any]:
        """取消收藏：``POST /c/c/post/rmstore_pc``（用 fid/tid/uid，不是 pid）。"""

        return await self._pc_form(
            RMSTORE_PATH,
            {"fid": str(int(fid)), "tid": str(int(thread_id)), "uid": str(int(uid))},
            referer=f"{WEB_BASE}/p/{thread_id}?fr=personpage",
            what="取消收藏",
        )

    async def follow_forum(
        self, kw: str, *, forum_id: int, follow: bool = True
    ) -> dict[str, Any]:
        """关注 / 取关吧：PC 接口 ``/c/c/forum/like_pc`` / ``/c/c/forum/unfavolike_pc``。

        抓包里出现的 ``jt`` / ``Acs-Token`` / ``user_id``（其实是 BDUSS）实测可以省掉，
        只留 ``kw`` + ``fid`` + ``st_type``。
        """

        if follow:
            fields = {
                "kw": kw,
                "fid": str(int(forum_id)),
                "st_type": "recom_flist_like_frs",
                "pagefrom": "FRS",
                "user_name": "",
                "has_head": "0",
            }
            path, what = FOLLOW_PC_PATH, "关注吧"
        else:
            fields = {"kw": kw, "fid": str(int(forum_id)), "st_type": "from_frs"}
            path, what = UNFOLLOW_PC_PATH, "取关吧"
        return await self._pc_form(path, fields, referer=f"{WEB_BASE}/f?kw={quote(kw)}", what=what)

    async def _pc_form(
        self, path: str, fields: dict[str, str], *, referer: str, what: str
    ) -> dict[str, Any]:
        """PC 表单通用请求：字段 + 网页 tbs + PC 签名。"""

        self._precheck()
        client = await self._get_client()
        tbs = await self._web_tbs()
        form = {**fields, "tbs": tbs, "subapp_type": "pc", "_client_type": "20"}
        form["sign"] = compute_pc_sign(form)
        try:
            response = await client.post(
                WEB_BASE + path,
                data=form,
                headers={
                    "User-Agent": WEB_UA,
                    "Cookie": f"BDUSS={self._bduss}",
                    "Origin": WEB_BASE,
                    "Referer": referer,
                    "X-Requested-With": "XMLHttpRequest",
                    "Accept": "application/json, text/plain, */*",
                },
                follow_redirects=True,
            )
        except httpx.HTTPError as err:
            raise ToolError(NETWORK_ERROR, f"{what}请求失败：{type(err).__name__}", retryable=True) from err
        self._guard_response(response)
        try:
            body = response.json()
        except ValueError as err:
            raise ToolError(UPSTREAM_ERROR, f"{what}返回非 JSON", retryable=True) from err
        self._guard_payload(body)
        self._parse(body)
        return body

    async def followed_forums(self, *, page_size: int = 200) -> list[str]:
        """当前账号关注了哪些吧（读接口，可用来核对关注是否真的生效）。"""

        return await self._forum_list(page_size=page_size)

    async def _forum_list(self, *, page_size: int = 200) -> list[str]:
        client = await self._get_client()
        names: list[str] = []
        for page in range(1, 6):
            form = {
                "BDUSS": self._bduss,
                "_client_version": "12.60.1.0",
                "friend_uid": "0",
                "page_no": str(page),
                "page_size": str(page_size),
            }
            form["sign"] = compute_sign(form)
            try:
                response = await client.post(
                    APP_BASE + "/c/f/forum/like",
                    data=form,
                    headers={"User-Agent": APP_UA},
                    follow_redirects=True,
                )
            except httpx.HTTPError as err:
                raise ToolError(NETWORK_ERROR, f"读关注列表失败：{type(err).__name__}", retryable=True) from err
            self._guard_response(response)
            try:
                payload = response.json()
            except ValueError as err:
                raise ToolError(UPSTREAM_ERROR, "关注列表返回非 JSON", retryable=True) from err
            if _as_int(payload.get("error_code")) != 0:
                raise ToolError(
                    UPSTREAM_ERROR,
                    f"读关注列表失败（error_code={payload.get('error_code')}）",
                    retryable=False,
                )
            forum_list = payload.get("forum_list") or {}
            for key in ("non-gconforum", "gconforum"):
                for row in forum_list.get(key) or []:
                    name = str(row.get("name") or "")
                    if name and name not in names:
                        names.append(name)
            if not _as_int(payload.get("has_more")):
                break
        return names

    # ------------------------------------------------------------ 签到

    async def sign_forum(self, kw: str) -> dict[str, Any]:
        """吧签到：``POST /c/c/forum/sign``。

        返回 ``{"signed": bool, "already": bool, "bonus": int, "days": int}``。
        重复签到服务端不报错，只把 ``sign_bonus_point`` 给 0 —— 这不是失败。
        """

        self._precheck()
        client = await self._get_client()
        tbs, _nick, _uid = await self._posting_login()
        form = {"BDUSS": self._bduss, "_client_version": "22.13.1.0", "kw": kw, "tbs": tbs}
        form["sign"] = compute_sign(form)
        try:
            response = await client.post(
                APP_BASE + SIGN_PATH,
                data=form,
                headers={"User-Agent": APP_UA, "Pragma": "no-cache"},
                follow_redirects=True,
            )
        except httpx.HTTPError as err:
            raise ToolError(NETWORK_ERROR, f"签到请求失败：{type(err).__name__}", retryable=True) from err
        self._guard_response(response)
        try:
            payload = response.json()
        except ValueError as err:
            raise ToolError(UPSTREAM_ERROR, "签到返回非 JSON", retryable=True) from err
        self._guard_payload(payload)
        self._parse(payload)
        info = payload.get("user_info") if isinstance(payload.get("user_info"), dict) else {}
        bonus = _as_int(info.get("sign_bonus_point") or 0)
        days = _as_int(info.get("cont_sign_num") or info.get("total_sign_num") or 0)
        return {"signed": bonus > 0, "already": bonus == 0, "bonus": bonus, "days": days}

    # ------------------------------------------------------------ 删帖

    async def identity(self) -> int:
        """登录一次并返回自己的 uid（删帖归属校验用；结果缓存在实例上）。"""

        if self._uid:
            return self._uid
        _tbs, _nick, uid = await self._posting_login()
        return uid

    async def delete_thread(self, thread_id: int, *, fid: int) -> BdussResult:
        """删主题帖：``POST /c/c/bawu/delthread``（``z`` 是 tid）。

        这是吧务形态的接口，普通用户删**自己**的帖子同样走它，权限由服务端判定。
        """

        return await self._delete(
            DEL_THREAD_PATH,
            {"fid": str(int(fid)), "is_frs_mask": "0", "z": str(int(thread_id))},
            thread_id=int(thread_id),
        )

    async def delete_post(self, thread_id: int, *, fid: int, pid: int) -> BdussResult:
        """删某一层楼：``POST /c/c/bawu/delpost``（``z`` 是 tid，``pid`` 是楼层）。"""

        return await self._delete(
            DEL_POST_PATH,
            {"fid": str(int(fid)), "pid": str(int(pid)), "z": str(int(thread_id))},
            thread_id=int(thread_id),
        )

    async def _delete(self, path: str, fields: dict[str, str], *, thread_id: int) -> BdussResult:
        self._precheck()
        client = await self._get_client()
        tbs, _nick, uid = await self._posting_login()
        form = {"BDUSS": self._bduss, "tbs": tbs, **fields}
        form["sign"] = compute_sign(form)
        try:
            response = await client.post(
                APP_BASE + path,
                data=form,
                headers={"User-Agent": "tieba/12.64.1.1", "Pragma": "no-cache"},
                follow_redirects=True,
            )
        except httpx.HTTPError as err:
            raise ToolError(NETWORK_ERROR, f"删帖请求失败：{type(err).__name__}", retryable=True) from err
        self._guard_response(response)
        try:
            payload = response.json()
        except ValueError as err:
            raise ToolError(UPSTREAM_ERROR, "删帖返回非 JSON", retryable=True) from err
        self._guard_payload(payload)
        self._parse(payload)
        return BdussResult(thread_id=thread_id, data=payload, uid=uid)


__all__ = ["BdussChannel", "BdussResult", "compute_pc_sign", "compute_sign"]
