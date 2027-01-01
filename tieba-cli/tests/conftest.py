"""pytest 全局配置：把临时目录指到可写位置。

本机（以及沙箱里的 worktree）系统 TMP 可能不可写，pytest 默认会在那里建
临时目录并直接抛 FileNotFoundError / PermissionError。
"""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent

for _base in (
    _ROOT / ".tmp",
    Path(os.environ.get("LOCALAPPDATA", str(_ROOT))) / "Temp" / "tieba-cli",
):
    try:
        _base.mkdir(parents=True, exist_ok=True)
        # Use a fresh per-process directory: a stale ``pytest-of-<user>`` under the
        # shared base can be owned by a previous sandbox token and be unreadable.
        _cand = _base / f"pytest-work-{os.getpid()}"
        _cand.mkdir(parents=True, exist_ok=True)
        _probe = _cand / ".write-probe"
        _probe.write_text("x", encoding="utf-8")
        _probe.unlink()
        tempfile.tempdir = str(_cand)
        os.environ["TMP"] = os.environ["TEMP"] = str(_cand)
        break
    except OSError:
        continue


import pytest


@pytest.fixture
def tmp_path():
    """Override pytest's fixture that creates the base dir with ``mode=0o700``.

    The DSH Windows sandbox cannot access directories created with that mode
    (subsequent reads/writes fail with WinError 5).  Use the default mode and
    keep the same contract: a fresh, writable, per-test ``pathlib.Path``.
    """

    base = Path(tempfile.gettempdir())
    path = base / f"case-{uuid.uuid4().hex[:12]}"
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture(autouse=True)
def _isolate_tieba_env(monkeypatch):
    """测试不得受外部 TIEBA_* 环境影响。"""

    for name in (
        "TIEBA_TB_TOKEN",
        "TIEBA_BDUSS",
        "TIEBA_STOKEN",
        "TIEBA_CREDENTIALS",
        "TIEBA_BREAKER_STATE",
        "TIEBA_CONFIG_DIR",
        "TIEBA_APP_SCHEME",
        "TIEBA_IP_FAMILY",
        "TIEBA_BREAKER_MINUTES",
    ):
        monkeypatch.delenv(name, raising=False)
