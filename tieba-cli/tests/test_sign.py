"""吧签到：预览 / 成功 / 重复签到。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tieba_cli.config import Settings
from tieba_cli.creds import CredentialsStore
from tieba_cli.errors import CHANNEL_UNAVAILABLE, ToolError
from tieba_cli.services.act import ActService


def payload(text: str) -> dict[str, Any]:
    return json.loads(text.split("```json")[-1].split("```")[0])


class Client:
    def __init__(self, result: dict[str, Any] | None = None) -> None:
        self.result = result or {"signed": True, "already": False, "bonus": 8, "days": 12}
        self.calls: list[str] = []

    async def sign_forum(self, kw: str) -> dict[str, Any]:
        self.calls.append(kw)
        return self.result

    async def close(self) -> None:
        pass


def make(tmp_path, *, bduss: str = "fake-bduss", client: Client | None = None):
    store = CredentialsStore(tmp_path / "credentials.json")
    if bduss:
        store.import_credentials(bduss=bduss)
    fake = client or Client()
    service = ActService(
        store,
        Settings(credentials_path=store.path),
        gateway=None,
        bduss_factory=lambda _b, _s: fake,
    )
    return service, fake


async def test_sign_preview_does_not_send(tmp_path) -> None:
    service, client = make(tmp_path)
    data = payload(await service.sign("大肥鱼"))
    assert data["ok"] is True and data["preview"] is True
    assert data["forum"] == "大肥鱼"
    assert client.calls == []


async def test_sign_success(tmp_path) -> None:
    service, client = make(tmp_path)
    data = payload(await service.sign("大肥鱼", confirm=True))
    assert data["ok"] is True
    assert data["signed"] is True
    assert data["bonus"] == 8
    assert client.calls == ["大肥鱼"]


async def test_sign_already_signed_today_is_not_failure(tmp_path) -> None:
    service, client = make(
        tmp_path, client=Client({"signed": False, "already": True, "bonus": 0, "days": 12})
    )
    data = payload(await service.sign("大肥鱼", confirm=True))
    assert data["ok"] is True
    assert data["already"] is True
    assert data["signed"] is False


async def test_sign_without_credentials(tmp_path) -> None:
    service, client = make(tmp_path, bduss="")
    with pytest.raises(ToolError) as excinfo:
        await service.sign("大肥鱼", confirm=True)
    assert excinfo.value.code == CHANNEL_UNAVAILABLE
    assert client.calls == []


async def test_sign_empty_forum_rejected(tmp_path) -> None:
    service, _ = make(tmp_path)
    with pytest.raises(ToolError):
        await service.sign("  ", confirm=True)
