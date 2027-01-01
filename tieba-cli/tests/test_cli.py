"""CLI 冒烟测试：帮助、参数解析、写操作默认预览与 --confirm 转发。

全部把 gateway 与核心操作替换成假实现，不访问网络、不碰真实凭据。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import pytest
from click.testing import CliRunner

from tieba_cli import cli, core

COMMANDS = [
    "forum",
    "thread",
    "digest",
    "brief",
    "search",
    "hot",
    "user",
    "comment",
    "post",
    "like",
    "delete",
    "sign",
    "favorite",
    "follow",
    "auth",
]


@pytest.fixture
def cli_env(monkeypatch):
    """跳过真实 gateway，记录每次子命令转发给核心层的参数。"""

    calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
    scopes: list[bool] = []

    @asynccontextmanager
    async def fake_scope(with_gateway: bool):
        scopes.append(with_gateway)
        yield object()

    monkeypatch.setattr(cli, "_runtime_scope", fake_scope)

    def stub(name: str, *, text: str = "", ok: bool = True):
        async def fake(rt: Any, *args: Any, **kwargs: Any) -> core.ToolResult:
            calls.append((name, args, kwargs))
            return core.ToolResult(text or f"{name} ok", ok)

        monkeypatch.setattr(cli.core, name, fake)

    return calls, scopes, stub


def test_help_lists_all_15_commands() -> None:
    result = CliRunner().invoke(cli.cli, ["--help"])

    assert result.exit_code == 0
    for name in COMMANDS:
        assert name in result.output


@pytest.mark.parametrize("name", ["forum", "thread", "brief", "search", "hot", "user"])
def test_read_command_help_has_format_option(name: str) -> None:
    result = CliRunner().invoke(cli.cli, [name, "--help"])

    assert result.exit_code == 0
    assert "--format" in result.output


@pytest.mark.parametrize(
    "name", ["comment", "post", "like", "delete", "sign", "favorite", "follow"]
)
def test_write_command_help_documents_confirm_gate(name: str) -> None:
    result = CliRunner().invoke(cli.cli, [name, "--help"])

    assert result.exit_code == 0
    assert "--confirm" in result.output


def test_forum_forwards_all_parameters(cli_env) -> None:
    calls, scopes, stub = cli_env
    stub("forum")

    result = CliRunner().invoke(
        cli.cli,
        [
            "forum",
            "python",
            "--sort",
            "hot",
            "--page",
            "2",
            "--limit",
            "5",
            "--format",
            "md",
        ],
    )

    assert result.exit_code == 0
    assert result.output.strip() == "forum ok"
    assert scopes == [True]
    assert calls == [
        ("forum", ("python",), {"sort": "hot", "page": 2, "limit": 5, "format": "md"})
    ]


def test_thread_forwards_all_parameters(cli_env) -> None:
    calls, _scopes, stub = cli_env
    stub("thread")

    result = CliRunner().invoke(
        cli.cli,
        [
            "thread",
            "https://tieba.baidu.com/p/123",
            "--page",
            "2",
            "--pages",
            "3",
            "--floors",
            "30",
            "--comments",
            "0",
            "--format",
            "md",
            "--dedupe",
            "off",
        ],
    )

    assert result.exit_code == 0
    assert calls == [
        (
            "thread",
            ("https://tieba.baidu.com/p/123",),
            {
                "page": 2,
                "pages": 3,
                "floors": 30,
                "comments": 0,
                "format": "md",
                "dedupe": "off",
            },
        )
    ]


def test_digest_forwards_all_parameters(cli_env) -> None:
    calls, _scopes, stub = cli_env
    stub("digest")

    result = CliRunner().invoke(
        cli.cli,
        [
            "digest",
            "python",
            "--threads",
            "5",
            "--samples",
            "2",
            "--max-chars",
            "3000",
            "--format",
            "json",
        ],
    )

    assert result.exit_code == 0
    assert calls == [
        (
            "digest",
            ("python",),
            {"threads": 5, "samples": 2, "max_chars": 3000, "format": "json"},
        )
    ]


def test_brief_forwards_all_parameters(cli_env) -> None:
    calls, _scopes, stub = cli_env
    stub("brief")

    result = CliRunner().invoke(
        cli.cli,
        [
            "brief",
            "123",
            "--max-chars",
            "2000",
            "--pages",
            "2",
            "--format",
            "md",
            "--sort",
            "new",
        ],
    )

    assert result.exit_code == 0
    assert calls == [
        (
            "brief",
            ("123",),
            {"max_chars": 2000, "pages": 2, "format": "md", "sort": "new"},
        )
    ]


def test_search_hot_user_forward_parameters(cli_env) -> None:
    calls, _scopes, stub = cli_env
    stub("search")
    stub("hot")
    stub("user")
    runner = CliRunner()

    assert (
        runner.invoke(
            cli.cli,
            [
                "search",
                "asyncio",
                "--forum",
                "python",
                "--page",
                "2",
                "--limit",
                "10",
                "--format",
                "json",
            ],
        ).exit_code
        == 0
    )
    assert runner.invoke(cli.cli, ["hot", "--limit", "5", "--format", "md"]).exit_code == 0
    assert (
        runner.invoke(cli.cli, ["user", "someone", "--limit", "3", "--format", "md"]).exit_code
        == 0
    )

    assert calls == [
        (
            "search",
            ("asyncio",),
            {"forum": "python", "page": 2, "limit": 10, "format": "json"},
        ),
        ("hot", (), {"limit": 5, "format": "md"}),
        ("user", ("someone",), {"limit": 3, "format": "md"}),
    ]


@pytest.mark.parametrize(
    "argv, name, args, kwargs",
    [
        (["comment", "123", "hello"], "comment", ("123", "hello"), {"confirm": False}),
        (
            ["comment", "123", "hello", "--confirm"],
            "comment",
            ("123", "hello"),
            {"confirm": True},
        ),
        (["post", "python", "title", "body"], "post", ("python", "title", "body"), {"confirm": False}),
        (
            ["post", "python", "title", "body", "--confirm"],
            "post",
            ("python", "title", "body"),
            {"confirm": True},
        ),
        (["like", "123", "--op", "unlike"], "like", ("123",), {"op": "unlike", "confirm": False}),
        (["like", "123", "--confirm"], "like", ("123",), {"op": "like", "confirm": True}),
        (["delete", "123"], "delete", ("123",), {"kind": "thread", "pid": 0, "confirm": False}),
        (
            ["delete", "123", "--kind", "post", "--pid", "456", "--confirm"],
            "delete",
            ("123",),
            {"kind": "post", "pid": 456, "confirm": True},
        ),
        (["sign", "python"], "sign", ("python",), {"confirm": False}),
        (["sign", "python", "--confirm"], "sign", ("python",), {"confirm": True}),
        (["favorite", "123"], "favorite", ("123",), {"op": "collect", "confirm": False}),
        (
            ["favorite", "123", "--op", "uncollect", "--confirm"],
            "favorite",
            ("123",),
            {"op": "uncollect", "confirm": True},
        ),
        (["follow", "python"], "follow", ("python",), {"op": "follow", "confirm": False}),
        (
            ["follow", "python", "--op", "unfollow", "--confirm"],
            "follow",
            ("python",),
            {"op": "unfollow", "confirm": True},
        ),
    ],
)
def test_write_commands_default_preview_and_forward_confirm(
    cli_env, argv, name, args, kwargs
) -> None:
    calls, scopes, stub = cli_env
    stub(name)

    result = CliRunner().invoke(cli.cli, argv)

    assert result.exit_code == 0
    assert scopes == [True]
    assert calls == [(name, args, kwargs)]


def test_auth_defaults_to_status_without_starting_gateway(cli_env) -> None:
    calls, scopes, stub = cli_env
    stub("auth")

    result = CliRunner().invoke(cli.cli, ["auth"])

    assert result.exit_code == 0
    assert scopes == [False]
    assert calls == [
        (
            "auth",
            (),
            {
                "action": "status",
                "tb_token": "",
                "bduss": "",
                "stoken": "",
                "confirm": False,
            },
        )
    ]


def test_auth_accepts_positional_and_option_action(cli_env) -> None:
    calls, _scopes, stub = cli_env
    stub("auth")
    runner = CliRunner()

    assert runner.invoke(cli.cli, ["auth", "status"]).exit_code == 0
    assert runner.invoke(cli.cli, ["auth", "--action", "status"]).exit_code == 0

    assert [call[2]["action"] for call in calls] == ["status", "status"]


def test_auth_import_forwards_credentials_and_resume_requires_confirm(cli_env) -> None:
    calls, _scopes, stub = cli_env
    stub("auth")
    runner = CliRunner()

    imported = runner.invoke(
        cli.cli,
        [
            "auth",
            "import",
            "--tb-token",
            "tb",
            "--bduss",
            "bd",
            "--stoken",
            "st",
        ],
    )
    resumed = runner.invoke(cli.cli, ["auth", "resume", "--confirm"])

    assert imported.exit_code == 0
    assert resumed.exit_code == 0
    assert calls == [
        (
            "auth",
            (),
            {
                "action": "import",
                "tb_token": "tb",
                "bduss": "bd",
                "stoken": "st",
                "confirm": False,
            },
        ),
        (
            "auth",
            (),
            {
                "action": "resume",
                "tb_token": "",
                "bduss": "",
                "stoken": "",
                "confirm": True,
            },
        ),
    ]


def test_core_error_renders_and_exits_nonzero(cli_env) -> None:
    _calls, _scopes, stub = cli_env
    stub("forum", text="**forum 失败**：`CRED_MISSING`", ok=False)

    result = CliRunner().invoke(cli.cli, ["forum", "python"])

    assert result.exit_code == 1
    assert "CRED_MISSING" in result.output
