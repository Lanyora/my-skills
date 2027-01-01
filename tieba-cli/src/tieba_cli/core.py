"""运行时与命令实现。

CLI 只依赖本模块：它负责启动/关闭 gateway，并给每个操作套上统一的错误边界
（把 :class:`ToolError` 和意外异常渲染成 Markdown + JSON，绝不向上抛）。

安全边界在各自模块：出站脱敏看 ``guard.py``，风控熔断看 ``breaker.py``，
写操作的预览 / 限频 / 回读核对看 ``services/act.py``。
"""

from __future__ import annotations

import logging
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable

from .breaker import BreakerStore
from .config import Settings
from .creds import CredentialsStore
from .errors import (
    INTERNAL_ERROR,
    INVALID_ARGUMENT,
    NOT_IMPLEMENTED,
    ToolError,
)
from .gateway.aiotieba_gateway import AiotiebaGateway
from .models import ForumPage, ThreadDetail
from .render import (
    render_auth,
    render_brief,
    render_error,
    render_forum,
    render_thread,
)
from .render_act import render_auth_import
from .render_lists import render_hot, render_search, render_user
from .services.act import ActService
from .services.digest import build_digest, render_digest
from .target import parse_tid

LOGGER = logging.getLogger("tieba_cli")


def configure_logging() -> None:
    """日志只写 stderr，避免污染 stdout 上的正文与 JSON 块。"""

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    if not root.handlers:
        root.addHandler(handler)
    root.setLevel(logging.WARNING)
    logging.getLogger("aiotieba").setLevel(logging.ERROR)


@dataclass(frozen=True, slots=True)
class ToolResult:
    """一次命令的结果：渲染后的文本 + 是否成功；``ok`` 决定进程退出码。"""

    text: str
    ok: bool = True


class Runtime:
    """进程内单例：Gateway + 写通道服务 + 配置（测试可注入 fake）。"""

    def __init__(self) -> None:
        self.settings: Settings = Settings.from_env()
        self.gateway: AiotiebaGateway | Any | None = None
        self.store: CredentialsStore = CredentialsStore.from_settings(self.settings)
        self.breaker: BreakerStore = BreakerStore(self.settings.breaker_path)
        self.act: ActService | Any | None = None

    def reload(self) -> None:
        """从环境变量重新读取配置、凭据路径与熔断状态路径。"""

        self.settings = Settings.from_env()
        self.store = CredentialsStore.from_settings(self.settings)
        self.breaker = BreakerStore(self.settings.breaker_path)

    def set_gateway(self, gateway: Any) -> None:
        self.gateway = gateway
        self.act = ActService(
            self.store, self.settings, gateway=gateway, breaker=self.breaker
        )

    def get_gateway(self) -> Any:
        if self.gateway is None:
            raise ToolError(
                NOT_IMPLEMENTED, "Gateway 尚未初始化（尚未进入运行时上下文）", retryable=True
            )
        return self.gateway

    def get_act(self) -> ActService | Any:
        if self.act is None:
            self.act = ActService(
                self.store, self.settings, gateway=self.gateway, breaker=self.breaker
            )
        return self.act

    @asynccontextmanager
    async def open(self) -> AsyncIterator["Runtime"]:
        """启动 gateway 并在退出时关闭。"""

        configure_logging()
        self.reload()
        gateway = AiotiebaGateway(self.settings)
        try:
            await gateway.start()
        except BaseException:
            await gateway.close()
            raise
        self.set_gateway(gateway)
        try:
            yield self
        finally:
            self.gateway = None
            self.act = None
            await gateway.close()


runtime = Runtime()


# ---------------------------------------------------------------- 错误边界


async def _guard(command: str, impl: Callable[[], Awaitable[str]]) -> ToolResult:
    """执行操作并把所有异常渲染成统一输出。"""

    try:
        return ToolResult(await impl(), True)
    except ToolError as err:
        return ToolResult(render_error(err, command=command), False)
    except Exception as err:  # noqa: BLE001 - 边界兜底，绝不向上抛
        LOGGER.exception("%s 未处理异常", command)
        return ToolResult(
            render_error(
                ToolError(INTERNAL_ERROR, f"{type(err).__name__}: {err}", retryable=False),
                command=command,
            ),
            False,
        )


# ---------------------------------------------------------------- 读操作


async def forum(
    rt: Runtime,
    kw: str,
    sort: str = "latest",
    page: int = 1,
    limit: int = 20,
    format: str = "both",
) -> ToolResult:
    async def _impl() -> str:
        page_obj: ForumPage = await rt.get_gateway().forum_threads(kw, sort, page, limit)
        return render_forum(page_obj, fmt=format)

    return await _guard("forum", _impl)


async def digest(
    rt: Runtime,
    kw: str,
    threads: int = 10,
    samples: int = 3,
    max_chars: int = 8000,
    format: str = "both",
) -> ToolResult:
    async def _impl() -> str:
        markdown, payload = await build_digest(
            rt.get_gateway(), kw, threads=threads, samples=samples, max_chars=max_chars
        )
        return render_digest(markdown, payload, fmt=format)

    return await _guard("digest", _impl)


async def thread(
    rt: Runtime,
    target: str,
    page: int = 1,
    pages: int = 1,
    floors: int = 20,
    comments: int = 3,
    format: str = "both",
    dedupe: str = "auto",
) -> ToolResult:
    async def _impl() -> str:
        tid = parse_tid(target)
        span = max(1, min(int(pages), 10))
        gateway = rt.get_gateway()
        if span == 1:
            detail: ThreadDetail = await gateway.thread(
                tid, page=page, floors=floors, comments=comments
            )
        else:
            # 一次连读多页：轮次从 N 降到 1，间隔由服务端控制（比 agent 猛刷温和）
            detail = await gateway.thread_pages(
                tid, page=page, pages=span, floors=floors, comments=comments
            )
            detail.requested_pages = span
        return render_thread(detail, comments=comments, fmt=format, dedupe=dedupe)

    return await _guard("thread", _impl)


async def brief(
    rt: Runtime,
    target: str,
    max_chars: int = 4000,
    pages: int = 1,
    format: str = "both",
    sort: str = "hot",
) -> ToolResult:
    async def _impl() -> str:
        tid = parse_tid(target)
        span = max(1, min(int(pages), 10))
        gateway = rt.get_gateway()
        # 每页取满 30 层（接口页大小上限），不取楼中楼以节省时间。
        if span == 1:
            detail: ThreadDetail = await gateway.thread(tid, page=1, floors=30, comments=0)
        else:
            detail = await gateway.thread_pages(
                tid, page=1, pages=span, floors=30, comments=0
            )
        return render_brief(detail, max_chars=max_chars, fmt=format, sort=sort)

    return await _guard("brief", _impl)


async def search(
    rt: Runtime,
    q: str,
    forum: str | None = None,
    page: int = 1,
    limit: int = 20,
    format: str = "both",
) -> ToolResult:
    async def _impl() -> str:
        page_obj = await rt.get_gateway().search(q, forum, page=page, limit=limit)
        return render_search(page_obj, fmt=format)

    return await _guard("search", _impl)


async def hot(rt: Runtime, limit: int = 20, format: str = "both") -> ToolResult:
    async def _impl() -> str:
        topics = await rt.get_gateway().hot(limit)
        return render_hot(topics, fmt=format)

    return await _guard("hot", _impl)


async def user(
    rt: Runtime, target: str, limit: int = 10, format: str = "both"
) -> ToolResult:
    async def _impl() -> str:
        profile = await rt.get_gateway().user(target, limit)
        return render_user(profile, fmt=format)

    return await _guard("user", _impl)


# ---------------------------------------------------------------- 凭据


async def auth(
    rt: Runtime,
    action: str = "status",
    tb_token: str = "",
    bduss: str = "",
    stoken: str = "",
    confirm: bool = False,
) -> ToolResult:
    async def _impl() -> str:
        if action == "status":
            status = rt.store.status()
            status["risk"] = rt.breaker.status()
            return render_auth(status)
        if action == "resume":
            state = rt.breaker.status()
            if not state.get("paused"):
                status = rt.store.status()
                status["risk"] = state
                return render_auth(status)
            if not confirm:
                raise ToolError(
                    INVALID_ARGUMENT,
                    "解除熔断需要先在浏览器里正常处理完验证，再加 --confirm 重新执行",
                    retryable=False,
                    details={
                        "paused_until": state.get("paused_until"),
                        "reason": state.get("reason"),
                    },
                )
            rt.breaker.resume()
            status = rt.store.status()
            status["risk"] = rt.breaker.status()
            return render_auth(status)
        if action == "import":
            values = {
                "tb_token": tb_token.strip(),
                "bduss": bduss.strip(),
                "stoken": stoken.strip(),
            }
            imported = [name for name, value in values.items() if value]
            if not imported:
                raise ToolError(
                    INVALID_ARGUMENT,
                    "import 至少需要 tb_token 或 bduss（可附带 stoken）",
                    retryable=False,
                )
            status = rt.store.import_credentials(**values)
            return render_auth_import(status, imported=imported)
        raise ToolError(
            NOT_IMPLEMENTED,
            f"tieba auth 只支持 status / import / resume，收到 {action!r}",
            retryable=False,
        )

    return await _guard("auth", _impl)


# ---------------------------------------------------------------- 写通道


async def comment(rt: Runtime, target: str, text: str, confirm: bool = False) -> ToolResult:
    async def _impl() -> str:
        return await rt.get_act().comment(target, text, confirm=confirm)

    return await _guard("comment", _impl)


async def post(
    rt: Runtime, forum: str, title: str, content: str, confirm: bool = False
) -> ToolResult:
    async def _impl() -> str:
        return await rt.get_act().post(forum, title, content, confirm=confirm)

    return await _guard("post", _impl)


async def favorite(
    rt: Runtime, target: str, op: str = "collect", confirm: bool = False
) -> ToolResult:
    async def _impl() -> str:
        return await rt.get_act().favorite(target, op=op, confirm=confirm)

    return await _guard("favorite", _impl)


async def follow(
    rt: Runtime, forum: str, op: str = "follow", confirm: bool = False
) -> ToolResult:
    async def _impl() -> str:
        return await rt.get_act().follow(forum, op=op, confirm=confirm)

    return await _guard("follow", _impl)


async def sign(rt: Runtime, forum: str, confirm: bool = False) -> ToolResult:
    async def _impl() -> str:
        return await rt.get_act().sign(forum, confirm=confirm)

    return await _guard("sign", _impl)


async def delete(
    rt: Runtime,
    target: str,
    kind: str = "thread",
    pid: int = 0,
    confirm: bool = False,
) -> ToolResult:
    async def _impl() -> str:
        return await rt.get_act().delete(target, kind=kind, pid=pid, confirm=confirm)

    return await _guard("delete", _impl)


async def like(
    rt: Runtime, target: str, op: str = "like", confirm: bool = False
) -> ToolResult:
    async def _impl() -> str:
        return await rt.get_act().like(target, op=op, confirm=confirm)

    return await _guard("like", _impl)


__all__ = [
    "Runtime",
    "ToolResult",
    "auth",
    "brief",
    "comment",
    "configure_logging",
    "delete",
    "digest",
    "favorite",
    "follow",
    "forum",
    "hot",
    "like",
    "post",
    "runtime",
    "search",
    "sign",
    "thread",
    "user",
]
