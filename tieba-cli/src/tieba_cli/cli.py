"""``tieba`` 命令行：15 个子命令。

设计约定：

* 写操作默认只返回预览，只有显式传 ``--confirm`` 才会真正发送；
* 输出为 Markdown + 末尾 ```json 机器可读块，``--format`` 可只取其中一种；
* 失败时把结构化结果打到 stdout，并以退出码 1 结束，方便脚本判断。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator, Awaitable, Callable

import click

from . import __version__, core
from .errors import INTERNAL_ERROR, ToolError
from .render import render_error

Operation = Callable[[core.Runtime], Awaitable[core.ToolResult]]


# ---------------------------------------------------------------- 运行帮助


@asynccontextmanager
async def _runtime_scope(with_gateway: bool) -> AsyncIterator[core.Runtime]:
    """为一条命令创建 Runtime；auth 不需要启动 gateway。"""

    rt = core.Runtime()
    if with_gateway:
        async with rt.open():
            yield rt
    else:
        yield rt


async def _invoke(operation: Operation, with_gateway: bool) -> core.ToolResult:
    async with _runtime_scope(with_gateway) as rt:
        return await operation(rt)


def _run(operation: Operation, *, with_gateway: bool = True) -> core.ToolResult:
    try:
        return asyncio.run(_invoke(operation, with_gateway))
    except Exception as exc:  # noqa: BLE001 - 启动失败也要给结构化输出
        return core.ToolResult(
            render_error(
                ToolError(
                    INTERNAL_ERROR,
                    f"{type(exc).__name__}: {exc}",
                    retryable=False,
                ),
                command="tieba",
            ),
            False,
        )


def _emit(operation: Operation, *, with_gateway: bool = True) -> None:
    result = _run(operation, with_gateway=with_gateway)
    click.echo(result.text)
    if not result.ok:
        raise click.exceptions.Exit(1)


# ---------------------------------------------------------------- 命令组


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, prog_name="tieba")
def cli() -> None:
    """百度贴吧命令行工具（刷吧 / 读帖 / 搜索 / 写操作）。

    写操作默认只返回预览，确认后追加 --confirm 才真正发出。
    """


# ---------------------------------------------------------------- 读操作


@cli.command()
@click.argument("kw")
@click.option(
    "--sort",
    default="latest",
    show_default=True,
    help="排序：latest 最新 / hot 热门 / reply 按回复",
)
@click.option("--page", type=int, default=1, show_default=True, help="页码")
@click.option("--limit", type=int, default=20, show_default=True, help="每页条数（最多 50）")
@click.option(
    "--format",
    "fmt",
    default="both",
    show_default=True,
    help="输出：both=Markdown+JSON / md=只要正文 / json=只要机器块",
)
def forum(kw: str, sort: str, page: int, limit: int, fmt: str) -> None:
    """刷吧：吧资料 + 主题帖列表。"""

    _emit(lambda rt: core.forum(rt, kw, sort=sort, page=page, limit=limit, format=fmt))


@cli.command()
@click.argument("target")
@click.option("--page", type=int, default=1, show_default=True, help="起始页")
@click.option("--pages", type=int, default=1, show_default=True, help="一次连读几页（上限 10）")
@click.option("--floors", type=int, default=20, show_default=True, help="每页楼层数（上限 30）")
@click.option("--comments", type=int, default=3, show_default=True, help="每层楼中楼条数（上限 10）")
@click.option(
    "--format",
    "fmt",
    default="both",
    show_default=True,
    help="输出：both / md / json",
)
@click.option(
    "--dedupe",
    default="auto",
    show_default=True,
    help="水楼折叠：auto 自动 / off 不折叠 / all 全折叠",
)
def thread(
    target: str,
    page: int,
    pages: int,
    floors: int,
    comments: int,
    fmt: str,
    dedupe: str,
) -> None:
    """读帖：主楼 + 楼层 + 楼中楼（TARGET 可为 tid 或链接）。"""

    _emit(
        lambda rt: core.thread(
            rt,
            target,
            page=page,
            pages=pages,
            floors=floors,
            comments=comments,
            format=fmt,
            dedupe=dedupe,
        )
    )


@cli.command()
@click.argument("kw")
@click.option("--threads", type=int, default=10, show_default=True, help="读多少个主题帖")
@click.option("--samples", type=int, default=3, show_default=True, help="每帖抽样页数")
@click.option("--max-chars", type=int, default=8000, show_default=True, help="摘要总预算")
@click.option(
    "--format",
    "fmt",
    default="both",
    show_default=True,
    help="输出：both / md / json",
)
def digest(kw: str, threads: int, samples: int, max_chars: int, fmt: str) -> None:
    """一个吧速览：多帖摘要（抽样，非全文）。"""

    _emit(
        lambda rt: core.digest(
            rt, kw, threads=threads, samples=samples, max_chars=max_chars, format=fmt
        )
    )


@cli.command()
@click.argument("target")
@click.option("--max-chars", type=int, default=4000, show_default=True, help="输出字符预算")
@click.option("--pages", type=int, default=1, show_default=True, help="一次连读几页（上限 10）")
@click.option(
    "--format",
    "fmt",
    default="both",
    show_default=True,
    help="输出：both / md / json",
)
@click.option(
    "--sort",
    default="hot",
    show_default=True,
    help="取样排序：hot 按赞 / new 按楼层最新 / both",
)
def brief(target: str, max_chars: int, pages: int, fmt: str, sort: str) -> None:
    """帖子紧凑摘要素材（≤max_chars）。"""

    _emit(
        lambda rt: core.brief(
            rt, target, max_chars=max_chars, pages=pages, format=fmt, sort=sort
        )
    )


@cli.command()
@click.argument("q")
@click.option("--forum", default=None, help="限定吧名；不传则全站搜索")
@click.option("--page", type=int, default=1, show_default=True, help="页码")
@click.option("--limit", type=int, default=20, show_default=True, help="每页条数（最多 50）")
@click.option(
    "--format",
    "fmt",
    default="both",
    show_default=True,
    help="输出：both / md / json",
)
def search(q: str, forum: str | None, page: int, limit: int, fmt: str) -> None:
    """吧内 / 全站搜索。"""

    _emit(
        lambda rt: core.search(
            rt, q, forum=forum, page=page, limit=limit, format=fmt
        )
    )


@cli.command()
@click.option("--limit", type=int, default=20, show_default=True, help="条数（最多 30）")
@click.option(
    "--format",
    "fmt",
    default="both",
    show_default=True,
    help="输出：both / md / json",
)
def hot(limit: int, fmt: str) -> None:
    """全站热议榜。"""

    _emit(lambda rt: core.hot(rt, limit=limit, format=fmt))


@cli.command()
@click.argument("target")
@click.option("--limit", type=int, default=10, show_default=True, help="近期主题帖条数（最多 30）")
@click.option(
    "--format",
    "fmt",
    default="both",
    show_default=True,
    help="输出：both / md / json",
)
def user(target: str, limit: int, fmt: str) -> None:
    """用户资料 + 近期主题帖（用户名 / uid / 主页链接）。"""

    _emit(lambda rt: core.user(rt, target, limit=limit, format=fmt))


# ---------------------------------------------------------------- 写操作


@cli.command()
@click.argument("target")
@click.argument("text")
@click.option("--confirm", is_flag=True, help="确认真发；不加只返回预览")
def comment(target: str, text: str, confirm: bool) -> None:
    """回复主题帖（默认预览，--confirm 才发出）。"""

    _emit(lambda rt: core.comment(rt, target, text, confirm=confirm))


@cli.command()
@click.argument("forum")
@click.argument("title")
@click.argument("content")
@click.option("--confirm", is_flag=True, help="确认真发；不加只返回预览")
def post(forum: str, title: str, content: str, confirm: bool) -> None:
    """发主题帖（默认预览，--confirm 才发出；需要 bduss）。"""

    _emit(lambda rt: core.post(rt, forum, title, content, confirm=confirm))


@cli.command()
@click.argument("target")
@click.option("--op", default="like", show_default=True, help="like 点赞 / unlike 取消")
@click.option("--confirm", is_flag=True, help="确认真发；不加只返回预览")
def like(target: str, op: str, confirm: bool) -> None:
    """主题帖点赞 / 取消（默认预览，--confirm 才发出）。"""

    _emit(lambda rt: core.like(rt, target, op=op, confirm=confirm))


@cli.command()
@click.argument("target")
@click.option("--kind", default="thread", show_default=True, help="thread 删整帖 / post 删楼层")
@click.option("--pid", type=int, default=0, show_default=True, help="kind=post 时的楼层 id")
@click.option("--confirm", is_flag=True, help="确认真删；不加只返回预览")
def delete(target: str, kind: str, pid: int, confirm: bool) -> None:
    """删自己发的主题帖或楼层（只删本账号内容）。"""

    _emit(lambda rt: core.delete(rt, target, kind=kind, pid=pid, confirm=confirm))


@cli.command()
@click.argument("forum")
@click.option("--confirm", is_flag=True, help="确认签到；不加只返回预览")
def sign(forum: str, confirm: bool) -> None:
    """吧签到（一天一次）。"""

    _emit(lambda rt: core.sign(rt, forum, confirm=confirm))


@cli.command()
@click.argument("target")
@click.option("--op", default="collect", show_default=True, help="collect 收藏 / uncollect 取消")
@click.option("--confirm", is_flag=True, help="确认执行；不加只返回预览")
def favorite(target: str, op: str, confirm: bool) -> None:
    """收藏 / 取消收藏主题帖（默认预览）。"""

    _emit(lambda rt: core.favorite(rt, target, op=op, confirm=confirm))


@cli.command()
@click.argument("forum")
@click.option("--op", default="follow", show_default=True, help="follow 关注 / unfollow 取关")
@click.option("--confirm", is_flag=True, help="确认执行；不加只返回预览")
def follow(forum: str, op: str, confirm: bool) -> None:
    """关注 / 取关某个吧（默认预览）。"""

    _emit(lambda rt: core.follow(rt, forum, op=op, confirm=confirm))


# ---------------------------------------------------------------- 凭据与熔断


@cli.command()
@click.argument("action_alias", required=False, metavar="[ACTION]")
@click.option(
    "--action",
    "action_",
    default=None,
    help="status 查看（默认）/ import 导入凭据 / resume 解除熔断",
)
@click.option("--tb-token", default="", help="导入 tb_token（claw 通道）")
@click.option("--bduss", default="", help="导入 BDUSS（任意吧写通道）")
@click.option("--stoken", default="", help="导入 stoken（可附带）")
@click.option("--confirm", is_flag=True, help="resume 时确认解除熔断")
def auth(
    action_alias: str | None,
    action_: str | None,
    tb_token: str,
    bduss: str,
    stoken: str,
    confirm: bool,
) -> None:
    """凭据与风控：status / import / resume。

    可写 ``tieba auth status``，也可写 ``tieba auth --action status``。
    resume 只应在浏览器里人工处理完百度验证后使用，且必须加 --confirm。
    """

    action = action_ or action_alias or "status"
    _emit(
        lambda rt: core.auth(
            rt,
            action=action,
            tb_token=tb_token,
            bduss=bduss,
            stoken=stoken,
            confirm=confirm,
        ),
        with_gateway=False,
    )


def main() -> None:
    """程序入口：无论 `tieba` 还是 `python -m tieba_cli.cli`，帮助里都显示 `tieba`。"""

    cli(prog_name="tieba")


if __name__ == "__main__":
    main()
