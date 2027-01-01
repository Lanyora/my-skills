"""``target`` 参数解析与常用链接构造。

支持：

* ``8537603600``
* ``https://tieba.baidu.com/p/8537603600?pid=148759958127``
* ``tieba.baidu.com/p/8537603600``
* ``/p/8537603600``
"""

from __future__ import annotations

import re
from urllib.parse import quote, unquote, urlparse

from .errors import INVALID_TARGET, ToolError

_TID_IN_PATH = re.compile(r"/p/(\d+)")
_TID_ANY = re.compile(r"(?:^|[^\d])(\d{5,})(?:[^\d]|$)")
_USER_ID_QUERY = re.compile(r"[?&](?:id|un)=([^&#]+)")


def parse_tid(target: str) -> int:
    """从 URL / 裸 tid 中解析主题帖 tid。"""

    raw = (target or "").strip()
    if not raw:
        raise ToolError(INVALID_TARGET, "target 不能为空", retryable=False)

    if raw.isdigit():
        return int(raw)

    match = _TID_IN_PATH.search(raw)
    if match:
        return int(match.group(1))

    match = _TID_ANY.search(raw)
    if match:
        return int(match.group(1))

    raise ToolError(
        INVALID_TARGET,
        f"无法从 {target!r} 解析出 tid；请传数字 tid 或 https://tieba.baidu.com/p/<tid>",
        retryable=False,
    )


def parse_user_target(target: str) -> str | int:
    """解析用户标识：数字 uid / 用户名 / 主页 URL。

    主页 URL 取值优先级：``id=``（portrait，例如 ``tb.1.xxx``）> ``un=``（用户名）。
    """

    raw = (target or "").strip()
    if not raw:
        raise ToolError(INVALID_TARGET, "target 不能为空", retryable=False)

    if raw.isdigit():
        return int(raw)

    if "tieba.baidu.com" in raw or raw.startswith("http"):
        parsed = urlparse(raw if "://" in raw else f"https://{raw}")
        match = _USER_ID_QUERY.search(f"?{parsed.query}")
        if match:
            value = unquote(match.group(1))
            return int(value) if value.isdigit() else value
        raise ToolError(
            INVALID_TARGET,
            f"无法从主页链接 {target!r} 解析用户；请传 uid、用户名或 /home/main?id=... 链接",
            retryable=False,
        )

    return raw


def thread_url(tid: int) -> str:
    return f"https://tieba.baidu.com/p/{tid}"


def forum_url(kw: str) -> str:
    return f"https://tieba.baidu.com/f?kw={quote(kw)}"


def user_url(user_name: str = "", portrait: str = "", user_id: int = 0) -> str:
    if portrait:
        return f"https://tieba.baidu.com/home/main?id={quote(portrait)}"
    if user_name:
        return f"https://tieba.baidu.com/home/main?un={quote(user_name)}"
    return f"https://tieba.baidu.com/home/main?un={user_id}"


def post_url(tid: int, pid: int) -> str:
    return f"https://tieba.baidu.com/p/{tid}?pid={pid}"


# ---------------------------------------------------------------- 链接清洗

#: 贴吧外链跳转：``http://tieba.baidu.com/mo/q/checkurl?url=<encoded>&urlrefer=...``
#: 整条链接都要吃掉（包括 ``urlrefer`` 等尾部参数），否则清洗后会残留 ``&urlrefer=``。
_CHECKURL_RE = re.compile(
    r"https?://[^\s\"'<>)\]]*?/mo/q/checkurl\?[^\s\"'<>)\]]+",
    re.IGNORECASE,
)
_URL_PARAM_RE = re.compile(r"[?&]url=([^&]+)")


def _decode_checkurl(link: str) -> str:
    """从一条 checkurl 链接里取出 ``url=`` 参数并解码；失败返回空串。"""

    match = _URL_PARAM_RE.search(link)
    if not match:
        return ""
    try:
        decoded = unquote(match.group(1))
    except Exception:  # pragma: no cover - unquote 几乎不会失败
        return ""
    if decoded.startswith(("http://", "https://")):
        return decoded
    return ""


def clean_url(url: str) -> str:
    """还原单条 ``/mo/q/checkurl?url=...`` 跳转链；无法还原时原样返回。"""

    if not url or "checkurl" not in url:
        return url
    match = _CHECKURL_RE.search(url)
    if not match:
        return url
    return _decode_checkurl(match.group(0)) or url


def clean_links(text: str) -> str:
    """把文本里所有 checkurl 跳转链替换成真实 URL（用于展示，JSON 不强制）。"""

    if not text or "checkurl" not in text:
        return text

    def _replace(match: re.Match[str]) -> str:
        decoded = _decode_checkurl(match.group(0))
        return decoded or match.group(0)

    return _CHECKURL_RE.sub(_replace, text)

#: HTML 标签、实体与表情占位符。
_TAG_RE = re.compile(r"<[^>]{1,400}>")
_ENTITY_RE = re.compile(r"&(?:#(\d{1,7})|#x([0-9a-fA-F]{1,6})|([a-zA-Z]{2,8}));?")
_NAMED = {"nbsp": " ", "amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'", "emsp": " ", "ensp": " "}


def strip_html(text: str) -> str:
    """去掉贴吧正文里的 HTML，逐条保留可读文字。

    贴吧的搜索摘要和楼层正文里混着 ``<img class="BDE_Smiley" src=...>``、
    ``<a href=".../i/sys/jump?...">`` 这类标签——直接吐给模型等于付钱读 HTML。
    表情图统一换成 ``[表情]``，图片标签丢掉（图片地址另有 ``images`` 字段）。
    """

    if not text:
        return ""
    value = str(text)
    value = re.sub(r'<img[^>]*class=["\']?BDE_Smiley[^>]*>', " [表情] ", value, flags=re.I)
    value = re.sub(r"<br\s*/?>", "\n", value, flags=re.I)
    value = _TAG_RE.sub("", value)

    def _entity(match: re.Match[str]) -> str:
        dec, hexa, name = match.groups()
        if dec:
            code = int(dec)
        elif hexa:
            code = int(hexa, 16)
        else:
            return _NAMED.get((name or "").lower(), match.group(0))
        return chr(code) if 0 < code <= 0x10FFFF else match.group(0)

    value = _ENTITY_RE.sub(_entity, value)
    # 解码后可能出现实体形式的标签（&lt;b&gt;），再剥一次
    value = _TAG_RE.sub("", value)
    return " ".join(value.split())
