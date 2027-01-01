"""ID 归一：所有标识符一律转字符串。

B 站有两类 ID 会掉精度：动态 id（≈1.26e18）与楼中楼 rpid（可能超过 2^53）。
按 JSON number 传会静默变值，所以全链路只用 ``to_id()`` 这一个实现。
"""

from __future__ import annotations

import re

_BVID_RE = re.compile(r"^BV[0-9A-Za-z]{10}$")


def to_id(value: object) -> str:
    """把任意 ID 值转成稳定的字符串；None → 空串。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        raise TypeError("bool 不是合法 ID")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"非整数 ID：{value}")
        return str(int(value))
    return str(value).strip()


def is_bvid(value: object) -> bool:
    return isinstance(value, str) and bool(_BVID_RE.match(value.strip()))


def is_aid(value: object) -> bool:
    try:
        return int(to_id(value)) > 0
    except (TypeError, ValueError):
        return False
