"""出站脱敏闸单测：七个标签各一条正例 + 契约里那串"不能误伤"的反例。

边界判断全部写在测试注释里——这些用例本身就是给后来改正则的人看的规格。
"""

from __future__ import annotations

import pytest

from tieba_cli.errors import OUTBOUND_BLOCKED, ToolError
from tieba_cli.guard import (
    PLACEHOLDER,
    assert_outbound,
    redact_preview,
    scan_outbound,
)

#: 一个 64 位、字母数字混合的长串——"长得像 BDUSS 的值"。
_LONG_CRED = "a1" * 32


# ------------------------------------------------------------------ 正例：每个标签一条


def test_bduss_name_with_assignment() -> None:
    assert scan_outbound("我的 BDUSS=abc123def456 别问") == ["bduss"]
    # 中文和名字之间没有空格也要拦：Python 的 \b 在这里会失效，故用 ASCII lookaround。
    assert scan_outbound("我的BDUSS=abc") == ["bduss"]


def test_bduss_is_case_insensitive_and_accepts_colon() -> None:
    assert scan_outbound("Bduss: abc") == ["bduss"]
    # 全角分隔符：中文输入法下很常见。
    assert scan_outbound("BDUSS＝abc") == ["bduss"]


def test_bduss_like_value_without_name() -> None:
    # 名字没出现，但值本身就是一条 64 位 base64 样长串 -> 仍按 bduss 拦。
    assert scan_outbound("cookie 是 " + _LONG_CRED) == ["bduss"]
    # 纯数字长串（订单号之类）不算凭据样：必须同时含字母和数字。
    assert scan_outbound("订单 " + "1" * 80) == []


def test_stoken_name_with_separator() -> None:
    assert scan_outbound("STOKEN=deadbeef") == ["stoken"]
    assert scan_outbound("我的stoken: deadbeef") == ["stoken"]


def test_cred_key_pairs() -> None:
    for text in (
        "token=abc123",
        "password=hunter2",
        "passwd: hunter2",
        "api_key: k-123456",
        "secret=shhh123",
        "Authorization: Bearer xyz",
        "我的token=abc",  # 中文粘连也拦
    ):
        assert "cred_key" in scan_outbound(text), text


def test_secret_value_from_caller() -> None:
    secret = "abcd1234567890"
    assert scan_outbound(f"看这个 {secret} 对不对", secrets=[secret]) == ["secret_value"]


def test_windows_path() -> None:
    assert scan_outbound(r"日志在 C:\Users\alice\app.log") == ["windows_path"]
    assert scan_outbound(r"盘符 D:\\data") == ["windows_path"]
    # 契约里点名的形态：「C:\ 盘」这种也算 windows_path。
    assert scan_outbound(r"存在 C:\ 盘") == ["windows_path"]
    # 正斜杠写法也收（前面没有字母粘连时不会和 URL 的 scheme 混淆）。
    assert scan_outbound("C:/Users/alice/app.log") == ["windows_path"]


def test_unix_home() -> None:
    assert scan_outbound("路径 /Users/alice/x") == ["unix_home"]
    assert scan_outbound("/home/foo/bar") == ["unix_home"]
    assert scan_outbound("配置在 /root/.x 下") == ["unix_home"]


def test_private_dir() -> None:
    assert scan_outbound("在 ~/.config/tieba-cli 下") == ["private_dir"]
    assert scan_outbound("看 credentials.json") == ["private_dir"]


# ------------------------------------------------------------------ 顺序与去重


def test_findings_are_deduped_in_fixed_order() -> None:
    text = "BDUSS=x /home/u C:\\x credentials.json token=abc token=def"
    # 标签顺序固定；token 出现两次、cred_key 也只报一次。
    assert scan_outbound(text) == [
        "bduss",
        "cred_key",
        "windows_path",
        "unix_home",
        "private_dir",
    ]


def test_secret_value_appears_once() -> None:
    secret = "abcd1234567890"
    assert scan_outbound(f"{secret} {secret}", secrets=[secret]) == ["secret_value"]


# ------------------------------------------------------------------ 反例：一条都不能误伤

_CLEAN_TEXTS = [
    # 贴吧黑话/数学：没有冒号、没有盘符、没有路径。
    ("+3", "楼层梗"),
    ("#(滑稽)", "贴吧表情，不是 Markdown 也不是路径"),
    ("100%", "百分号"),
    ("C++", "语言名；盘符正则需要 C: 后面跟斜杠"),
    ("A/B", "对照实验；不含盘符冒号"),
    ("2026-12-04", "日期，冒号规则只认字母盘符"),
    ("22:16", "时间；数字不是盘符"),
    ("1.5s", "小数"),
    (
        "我今天回帖被 230271 拦了，隔了半小时才好",
        "正常中文长句，含 6 位数字业务码",
    ),
    (
        "https://tieba.baidu.com/p/9511477810",
        "贴吧链接；注意 https:// 里的 s: 不能当盘符",
    ),
    ("CLI", "英文缩写"),
    ("API", "英文缩写"),
    ("DSH", "英文缩写"),
    ("QQ", "英文缩写"),
]


@pytest.mark.parametrize(
    "text,why",
    _CLEAN_TEXTS,
    ids=[str(index) for index in range(len(_CLEAN_TEXTS))],
)
def test_clean_text_is_not_flagged(text: str, why: str) -> None:
    # 每条反例的判断依据见 _CLEAN_TEXTS 里的说明。
    assert scan_outbound(text) == [], why


def test_bare_credential_name_is_not_flagged() -> None:
    # 「BDUSS 那个 cookie 是 HttpOnly」只是在解释机制：既没有值，也没有
    # 赋值/冒号。契约（"名字 + 赋值/等号/冒号"）不要求拦，拦了会把正常
    # 技术讨论挡在门外。这一条是边界判断，允许更保守的实现改成拦。
    assert scan_outbound("BDUSS 那个 cookie 是 HttpOnly") == []


def test_url_with_home_segment_is_not_flagged() -> None:
    # URL 里的 /home 前面是域名（字母），不是"独立路径"，不能当家目录拦。
    assert scan_outbound("https://example.com/home/index.html") == []


def test_talking_about_home_directory_is_not_flagged() -> None:
    # 只有 "/home" 这个词、后面没有斜杠，是在讨论目录本身而不是贴自己的路径；
    # 契约要求的是 ``/home/...`` 这种带后续路径的形态。
    assert scan_outbound("Linux 的 /home 分区一般多大？") == []
    # 而真贴出路径就拦。
    assert scan_outbound("我的东西在 /home/alice 下") == ["unix_home"]


def test_bare_key_at_end_is_not_flagged() -> None:
    # ``token=`` 后面什么都没有（行尾）：不构成键值对，放行。
    assert scan_outbound("参数写成 token=") == []
    # 只要后面跟了值（等号两边有空格也算）就是真的键值对，拦。
    assert scan_outbound("参数写成 token=abc123") == ["cred_key"]
    assert scan_outbound("参数写成 token = abc123") == ["cred_key"]


def test_short_secrets_do_not_participate() -> None:
    # 长度 < 6 的已知串会误伤正常文字（"abc" 到处都是），契约要求忽略。
    assert scan_outbound("abc def", secrets=["abc", ""]) == []


# ------------------------------------------------------------------ assert_outbound


def test_assert_outbound_raises_structured_error() -> None:
    with pytest.raises(ToolError) as excinfo:
        assert_outbound("BDUSS=abc123", field="评论正文")

    error = excinfo.value
    assert error.code == OUTBOUND_BLOCKED
    assert error.retryable is False
    assert error.details == {"findings": ["bduss"], "field": "评论正文"}
    # 说清字段、命中的类别、怎么改。
    assert "评论正文" in error.message
    assert "BDUSS" in error.message
    assert "删掉" in error.message
    assert "论坛可见" in error.message


def test_assert_outbound_lists_all_categories() -> None:
    with pytest.raises(ToolError) as excinfo:
        assert_outbound("token=abc 和 C:\\Users\\x", field="主题帖正文")

    assert excinfo.value.details["findings"] == ["cred_key", "windows_path"]
    assert "token/password" in excinfo.value.message
    assert "Windows" in excinfo.value.message


def test_assert_outbound_default_field() -> None:
    with pytest.raises(ToolError) as excinfo:
        assert_outbound("STOKEN=deadbeef")

    assert excinfo.value.details["field"] == "内容"
    assert "内容未发出" in excinfo.value.message


def test_assert_outbound_passes_clean_text() -> None:
    assert assert_outbound("+3 支持一下，顺便看看 https://tieba.baidu.com/p/9511477810") is None


# ------------------------------------------------------------------ redact_preview


def test_redact_preview_hides_credential_and_path() -> None:
    text = r"BDUSS=abc123 和 C:\Users\x"
    redacted = redact_preview(text)

    assert "abc123" not in redacted
    assert "Users" not in redacted
    assert redacted.count(PLACEHOLDER) == 2
    assert redacted.startswith(PLACEHOLDER)


def test_redact_preview_uses_caller_secrets() -> None:
    secret = "abcd1234567890"
    redacted = redact_preview(f"看 {secret} 结尾", secrets=[secret])

    assert redacted == f"看 {PLACEHOLDER} 结尾"


def test_redact_preview_is_clean_noop() -> None:
    text = "+3 #(滑稽) https://tieba.baidu.com/p/9511477810"
    assert redact_preview(text) == text


def test_redact_preview_merges_overlapping_spans() -> None:
    # 已知凭据串正好落在 ``token=…`` 的值里：两段重叠，只替换一次，
    # 整个 ``token=值`` 一起隐藏（预览只求不露字）。
    text = "token=abcd1234567890"
    redacted = redact_preview(text, secrets=["abcd1234567890"])

    assert redacted == PLACEHOLDER
    assert "abcd1234567890" not in redacted
