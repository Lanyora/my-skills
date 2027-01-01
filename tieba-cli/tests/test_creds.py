"""凭据导入 / 打码 / 状态单测（不碰真实用户目录）。"""

from __future__ import annotations

import json

from tieba_cli.creds import CredentialsStore, mask


def make_store(tmp_path) -> CredentialsStore:
    return CredentialsStore(tmp_path / "credentials.json")


def test_status_without_file_is_all_missing(tmp_path) -> None:
    status = make_store(tmp_path).status()

    assert status["credentials_present"] is False
    assert status["channels"] == {"claw": "missing", "bduss": "missing", "read": "ready"}


def test_import_tb_token_writes_atomically_and_masks(tmp_path) -> None:
    store = make_store(tmp_path)
    status = store.import_credentials(tb_token="abcd12345678")

    assert store.exists()
    assert status["channels"]["claw"] == "ready"
    assert status["channels"]["bduss"] == "missing"
    assert status["masked"]["tb_token"] == "abcd…(len=12)"
    assert "abcd12345678" not in json.dumps(status, ensure_ascii=False)

    raw = json.loads(store.path.read_text(encoding="utf-8"))
    assert raw["version"] == 1
    assert raw["tb_token"] == "abcd12345678"
    assert raw["preferred"] == {"comment": "claw", "like": "claw"}
    assert raw["updated_at"]


def test_import_bduss_and_stoken(tmp_path) -> None:
    store = make_store(tmp_path)
    status = store.import_credentials(bduss="bduss-value", stoken="stoken-value")

    assert status["channels"]["bduss"] == "ready"
    assert status["channels"]["claw"] == "missing"
    assert status["masked"]["bduss"] == "bdus…(len=11)"
    assert "bduss-value" not in json.dumps(status, ensure_ascii=False)


def test_import_keeps_existing_fields(tmp_path) -> None:
    store = make_store(tmp_path)
    store.import_credentials(tb_token="token-aaaa")
    status = store.import_credentials(bduss="bduss-bbbb")

    assert status["channels"]["claw"] == "ready"
    assert status["channels"]["bduss"] == "ready"
    assert status["masked"]["tb_token"] == "toke…(len=10)"


def test_mask_helper() -> None:
    assert mask("") == ""
    assert mask("abcdefg") == "abcd…(len=7)"


def test_corrupted_file_loads_as_empty(tmp_path) -> None:
    store = make_store(tmp_path)
    store.path.write_text("{not json", encoding="utf-8")

    status = store.status()
    assert status["channels"]["claw"] == "missing"
    assert status["channels"]["bduss"] == "missing"


def test_save_fails_fast_without_hanging_when_dir_is_unwritable(tmp_path, monkeypatch) -> None:
    """目录不可写时必须快速抛 CRED_WRITE_FAILED，而不是卡在 tempfile 重试里。"""

    import builtins
    import time

    import pytest

    from tieba_cli.errors import ToolError

    store = CredentialsStore(tmp_path / "nested" / "credentials.json")
    real_open = builtins.open

    def deny_write(file, mode="r", *args, **kwargs):
        if "w" in mode:
            raise PermissionError(13, "Access is denied")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", deny_write)

    started = time.monotonic()
    with pytest.raises(ToolError) as excinfo:
        store.import_credentials(tb_token="abcd12345678")
    elapsed = time.monotonic() - started

    assert excinfo.value.code == "CRED_WRITE_FAILED"
    assert elapsed < 2.0
    assert "abcd12345678" not in str(excinfo.value.details) + excinfo.value.message


def test_env_token_overrides_missing_file(tmp_path, monkeypatch) -> None:
    store = CredentialsStore(tmp_path / "absent.json")
    monkeypatch.setenv("TIEBA_TB_TOKEN", "envtoken123456")

    status = store.status()

    assert status["channels"]["claw"] == "ready"
    assert status["masked"]["tb_token"] == "envt…(len=14)"
    assert "envtoken123456" not in json.dumps(status, ensure_ascii=False)
