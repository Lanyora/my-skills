"""协议无关的工具调度：信封、guard 横幅、预算截断与调用日志。

CLI 入口 ``cli.py`` 直接消费 ``DispatchResult``；测试与其它宿主也可以通过
``call_tool`` 复用同一套 handler、渲染、信封与调用日志逻辑。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Callable

from .contract import budget, guard, render
from .contract.tools import by_name
from .kernel import errors
from .kernel.errors import BiliError

WRITE_TOOLS = frozenset({
    "like", "unlike", "comment_add", "comment_delete", "dynamic_delete",
    "follow", "unfollow", "coin", "triple",
    "favorite_add", "favorite_remove", "favorite_folder_create",
    "favorite_folder_delete", "favorite_move", "dm_send",
})


def kind(tool: str) -> str:
    """DECISIONS §4 + 写操作：video_* → browse，search_* → search，写工具 → write。"""
    if tool in WRITE_TOOLS:
        return "write"
    if tool.startswith("search_"):
        return "search"
    if tool.startswith("video_"):
        return "browse"
    return "read"


# 兼容既有调用点/文档里的私有名。
_kind = kind


def _record_call(**kwargs: Any) -> None:
    """读调用日志；测试里可整体替换。"""
    from . import runtime

    try:
        runtime.get().record_call(**kwargs)
    except Exception:
        pass


@dataclass(frozen=True)
class DispatchResult:
    """一次工具调用的协议无关结果。

    ``payload`` 是信封（成功 ``{ok, data}``；失败 ``{ok: false, code, message, next?}``），
    ``text`` 是渲染后的文本（受 20000 字符兜底与 guard 横幅约束），
    ``is_error`` 与信封的 ``ok`` 同步。
    """

    payload: dict[str, Any]
    text: str
    is_error: bool


async def call_tool(
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    record: Callable[..., None] | None = None,
) -> DispatchResult:
    """调度一次工具调用，并把异常收进错误信封。

    ``record`` 供宿主覆盖调用日志的落点（测试可整体替换）；不传则使用本模块的
    ``_record_call``。
    """
    started = time.perf_counter()
    recorder = _record_call if record is None else record
    spec = by_name().get(name)
    if spec is None:
        payload = {"ok": False, "code": "unknown_tool", "message": f"没有工具 {name}"}
        recorder(tool=name, kind="read", ok=False, ms=0)
        return DispatchResult(payload, json.dumps(payload, ensure_ascii=False), True)

    args = arguments or {}
    try:
        data = await spec.handler(args)
        if isinstance(data, dict):
            notice = guard.notice_for(name)
            if notice:
                data.setdefault("notice", notice)
        data, _trimmed = budget.fit(data)
        text = render.to_text(name, data)
        payload = {"ok": True, "data": data}
    except BiliError as exc:
        payload = exc.to_dict()
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        _record_failure(recorder, name, args, started)
        return DispatchResult(payload, text, True)
    except Exception as exc:  # 渲染/预算期异常也要变信封，不能逃到调用方
        payload = errors.from_exception(exc).to_dict()
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        _record_failure(recorder, name, args, started)
        return DispatchResult(payload, text, True)

    cid = None
    if isinstance(data, dict):
        cid = data.get("cid")
        if not cid and isinstance(data.get("video"), dict):
            cid = data["video"].get("cid")
    recorder(
        tool=name,
        kind=kind(name),
        bvid=args.get("bvid") or None,
        cid=cid,
        page=args.get("page") if isinstance(args.get("page"), int) else None,
        ok=True,
        ms=int((time.perf_counter() - started) * 1000),
        chars=len(text),
    )
    return DispatchResult(payload, text, False)


def _record_failure(
    recorder: Callable[..., None],
    name: str,
    args: dict[str, Any],
    started: float,
) -> None:
    recorder(
        tool=name,
        kind=kind(name),
        bvid=args.get("bvid") or None,
        ok=False,
        ms=int((time.perf_counter() - started) * 1000),
    )
