"""出站脱敏闸：写请求发出前拦下凭据与本地路径。

agent 常把 cookie、token、本机绝对路径顺手写进评论/主题帖正文，一旦发出
就撤不回。这一层在**请求发出前**做一次纯文本扫描，命中即拒绝。

设计取舍：

* **拒绝而不是静默删改**——静默改字比报错更危险：用户以为原话发出去了，
  实际内容已经被悄悄改掉。这里只负责拦，改由调用方自己改。
* **只认「键 + 分隔符」和「已知值原串」**，不按裸关键词拦。理由：吧里正常
  讨论 cookie 机制时会提到 ``BDUSS`` 这个名字（"BDUSS 那个 cookie 是
  HttpOnly"），只提名字不构成泄露；``BDUSS=``、``BDUSS: xxxx`` 才拦。
* **宁可漏一点，不能误伤**：``+3``、``#(滑稽)``、``C++``、``A/B``、
  ``100%``、时间日期、贴吧链接、正常英文缩写都必须原样放行。
* 纯标准库（``re``），不引入任何第三方依赖。

三个入口：

* :func:`scan_outbound` —— 只返回命中的标签，不抛异常；
* :func:`assert_outbound` —— 有命中就抛 ``OUTBOUND_BLOCKED``；
* :func:`redact_preview` —— 仅用于给人看的预览，把命中片段换成 ``[已隐藏]``。
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence

from .errors import OUTBOUND_BLOCKED, ToolError

#: 标签的固定顺序（``scan_outbound`` 的返回值按此去重排序）。
TAGS: tuple[str, ...] = (
    "bduss",
    "stoken",
    "cred_key",
    "secret_value",
    "windows_path",
    "unix_home",
    "private_dir",
)

#: 预览里替换命中片段的占位符。
PLACEHOLDER = "[已隐藏]"

# 词边界用 ASCII lookaround 而不是 \b：Python 的 \b 把中文当单词字符，
# 「我的BDUSS是」这种没有空格的写法会让 \b 失效。
_LEFT = r"(?<![A-Za-z0-9_])"
_RIGHT = r"(?![A-Za-z0-9_])"

# 键值分隔符，中文输入法下常见全角写法。
_SEP = r"[:=：＝]"
# 值的边界：空白、中文标点、换行都算结束。
_VALUE = r"[^\s，。！？；、]{0,200}"

#: ``BDUSS=`` / ``bduss:``（名字 + 分隔符；后面没有值也算，契约要求）。
_BDUSS_NAME = re.compile(
    rf"{_LEFT}bduss{_RIGHT}\s{{0,3}}{_SEP}\s{{0,3}}{_VALUE}",
    re.IGNORECASE,
)
#: ``STOKEN=`` / ``stoken:``。
_STOKEN_NAME = re.compile(
    rf"{_LEFT}stoken{_RIGHT}\s{{0,3}}{_SEP}\s{{0,3}}{_VALUE}",
    re.IGNORECASE,
)
#: 常见键值对；``api_key`` / ``access_token`` 这类带下划线的要整词匹配，
#: 所以长键排在前面（``_LEFT`` 已经排除了 ``_`` 前缀，避免只命中半截）。
_CRED_KEY = re.compile(
    rf"{_LEFT}"
    r"(?:access_token|refresh_token|api_key|secret_key|apikey|password|passwd|pwd|token|secret)"
    rf"{_RIGHT}\s{{0,3}}{_SEP}\s{{0,3}}[^\s，。！？；、]{{1,200}}",
    re.IGNORECASE,
)
#: 请求头里的 ``Authorization: Bearer …``。值里允许空格，吃到行尾/中文标点。
_AUTH_HEADER = re.compile(
    rf"{_LEFT}authorization{_RIGHT}\s{{0,3}}{_SEP}\s{{0,3}}[^\n，。！？；、]{{0,300}}",
    re.IGNORECASE,
)
#: 长得像 BDUSS 的值：不吃 ``/`` 起头的片段（那样 URL 路径段会被误伤；
#: lookbehind 把 ``/`` 也算进"不许紧跟"集合），长度门槛 64。
_BDUSS_VALUE = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+_=-]{64,}={0,2}(?![A-Za-z0-9+/=_-])")
#: Windows 盘符路径。前面的 lookbehind 挡掉 ``https://`` 里的 ``s:``，
#: 也挡掉 ``attachment:C:/…`` 之外的字母粘连；正斜杠写法一并收下。
_WINDOWS_PATH = re.compile(rf"{_LEFT}[A-Za-z]:[\\/](?:[^\s，。！？；、]{{0,200}})?")
#: 家目录绝对路径。前面的 lookbehind 排除 URL 里的 ``example.com/home``；
#: 后面必须跟 ``/`` 或 ``\``——光提一句 "/home 分区" 不算贴本机路径。
_UNIX_HOME = re.compile(
    r"(?<![A-Za-z0-9._~:/-])/(?:Users|home|root)[\\/][^\s，。！？；、]{0,200}",
    re.IGNORECASE,
)
#: 默认配置目录 / 凭据文件名（含后面的路径尾巴，预览时整体隐藏）。
_PRIVATE_DIR = re.compile(
    rf"{_LEFT}(?:\.config[\\/]tieba-cli|credentials\.json)",
    re.IGNORECASE,
)

#: 标签 -> 人的可读说法（只用于错误信息，不含任何命中原文）。
_TAG_LABELS: dict[str, str] = {
    "bduss": "BDUSS 凭据",
    "stoken": "STOKEN 凭据",
    "cred_key": "token/password 一类键值对",
    "secret_value": "已知凭据原文",
    "windows_path": "Windows 本机路径",
    "unix_home": "本机家目录路径",
    "private_dir": "本地配置目录/凭据文件",
}


def _looks_like_bduss(value: str) -> bool:
    """长串里同时有字母和数字才算凭据样；纯数字 ID / 长单词不算。"""

    has_digit = any(ch.isdigit() for ch in value)
    has_alpha = any(ch.isalpha() for ch in value)
    return has_digit and has_alpha


def _iter_spans(text: str, secrets: Sequence[str]) -> Iterator[tuple[str, int, int]]:
    """产出 ``(标签, 起, 止)``；同一标签可能多次产出，由调用方去重。"""

    for tag, pattern in (
        ("bduss", _BDUSS_NAME),
        ("stoken", _STOKEN_NAME),
        ("cred_key", _CRED_KEY),
        ("cred_key", _AUTH_HEADER),
        ("windows_path", _WINDOWS_PATH),
        ("unix_home", _UNIX_HOME),
        ("private_dir", _PRIVATE_DIR),
    ):
        for match in pattern.finditer(text):
            yield tag, match.start(), match.end()

    for match in _BDUSS_VALUE.finditer(text):
        if _looks_like_bduss(match.group()):
            yield "bduss", match.start(), match.end()

    # 已知凭据原串：长度 < 6 的短串不参与（"abc" 这种会误伤正常中文/英文）。
    for secret in secrets:
        value = str(secret) if secret is not None else ""
        if len(value) < 6:
            continue
        start = text.find(value)
        while start != -1:
            yield "secret_value", start, start + len(value)
            start = text.find(value, start + len(value))


def scan_outbound(text: str, secrets: Sequence[str] = ()) -> list[str]:
    """扫描待发内容，返回命中的标签（空列表 = 干净）。

    标签见 :data:`TAGS`，顺序固定、同一标签只报一次。
    """

    body = text or ""
    hit = {tag for tag, _, _ in _iter_spans(body, secrets or ())}
    return [tag for tag in TAGS if tag in hit]


def assert_outbound(
    text: str,
    secrets: Sequence[str] = (),
    *,
    field: str = "内容",
) -> None:
    """出站前断言：有命中就抛 ``OUTBOUND_BLOCKED``，一个字都不发。"""

    findings = scan_outbound(text, secrets)
    if not findings:
        return

    labels = "、".join(_TAG_LABELS[tag] for tag in findings)
    raise ToolError(
        OUTBOUND_BLOCKED,
        f"{field}未发出：里面出现了{labels}，这些内容一旦发出就撤不回。"
        f"请删掉那一小段再重试，只保留论坛可见的文字"
        f"（cookie/token 和本机路径都不要贴进帖子）。",
        retryable=False,
        details={"findings": findings, "field": field},
    )


def redact_preview(text: str, secrets: Sequence[str] = ()) -> str:
    """预览用：把命中片段替换成 ``[已隐藏]``。

    只服务于"发之前给人看一眼"，**不参与发送判定**——真正发不发的判断只走
    :func:`assert_outbound`。
    """

    body = text or ""
    spans = sorted((start, end) for _, start, end in _iter_spans(body, secrets or ()))
    if not spans:
        return body

    merged: list[list[int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])

    pieces: list[str] = []
    cursor = 0
    for start, end in merged:
        pieces.append(body[cursor:start])
        pieces.append(PLACEHOLDER)
        cursor = end
    pieces.append(body[cursor:])
    return "".join(pieces)


__all__ = [
    "TAGS",
    "PLACEHOLDER",
    "scan_outbound",
    "assert_outbound",
    "redact_preview",
]
