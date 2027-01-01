"""风控熔断状态机单测：全部走 tmp_path + 假时钟，不碰真实目录也不等真时间。"""

from __future__ import annotations

import json

import pytest

from tieba_cli.breaker import BreakerState, BreakerStore
from tieba_cli.errors import RISK_PAUSED, ToolError


class FakeClock:
    """手动推进的时钟；``clock=lambda: fake.now`` 的等价物。"""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def _clean_breaker_env(monkeypatch):
    """避免外部环境变量影响默认 30 分钟的断言。"""

    monkeypatch.delenv("TIEBA_BREAKER_MINUTES", raising=False)


def make_store(tmp_path, clock: FakeClock | None = None, **kwargs) -> BreakerStore:
    return BreakerStore(tmp_path / "breaker.json", clock=clock or FakeClock(), **kwargs)


# ------------------------------------------------------------------ 空状态


def test_missing_file_is_not_paused(tmp_path) -> None:
    store = make_store(tmp_path)

    store.check()  # 不抛
    assert store.load() == BreakerState()
    assert store.status() == {
        "paused": False,
        "paused_until": 0.0,
        "retry_after": 0,
        "reason": "",
        "code": 0,
    }


# ------------------------------------------------------------------ trip / check


def test_trip_pauses_writes_and_reports_retry_after(tmp_path) -> None:
    clock = FakeClock()
    store = make_store(tmp_path, clock)

    state = store.trip("HTTP 412", code=412)

    assert state.paused_until == clock.now + 30 * 60
    assert state.reason == "HTTP 412"
    assert state.code == 412
    assert state.tripped_at == clock.now

    with pytest.raises(ToolError) as excinfo:
        store.check()

    error = excinfo.value
    assert error.code == RISK_PAUSED
    assert error.retryable is True
    assert error.details == {"retry_after": 1800, "reason": "HTTP 412", "code": 412}
    # 提示里要出现原因与剩余秒数，方便调用方直接展示。
    assert "HTTP 412" in error.message
    assert "1800" in error.message


def test_retry_after_counts_down_and_rounds_up(tmp_path) -> None:
    clock = FakeClock()
    store = make_store(tmp_path, clock)
    store.trip("HTTP 403", code=403)

    clock.advance(0.5)
    with pytest.raises(ToolError) as excinfo:
        store.check()
    # 1799.5 秒 -> 向上取整 1800（"剩余整秒"不能少报）。
    assert excinfo.value.details["retry_after"] == 1800

    status = store.status()
    assert status["paused"] is True
    assert status["retry_after"] == 1800
    assert isinstance(status["retry_after"], int)


def test_releases_automatically_when_time_is_up(tmp_path) -> None:
    clock = FakeClock()
    store = make_store(tmp_path, clock)
    store.trip("百度安全验证", code=0)

    clock.advance(30 * 60)  # 恰好到点

    store.check()  # 不抛
    assert store.status()["paused"] is False
    assert store.status()["retry_after"] == 0


def test_custom_minutes(tmp_path) -> None:
    clock = FakeClock()
    store = make_store(tmp_path, clock, minutes=5)

    store.trip("HTTP 429", code=429)

    assert store.status()["retry_after"] == 300
    clock.advance(301)
    store.check()


def test_trip_minutes_argument_overrides_default(tmp_path) -> None:
    clock = FakeClock()
    store = make_store(tmp_path, clock)

    state = store.trip("验证码", code=5, minutes=1)

    assert state.paused_until == clock.now + 60


def test_second_trip_never_shortens_pause(tmp_path) -> None:
    clock = FakeClock()
    store = make_store(tmp_path, clock)

    first = store.trip("HTTP 403", code=403)
    clock.advance(600)

    # 5 分钟明显短于剩余时间：max(旧值, now+5min) 必须保住旧的 paused_until。
    again = store.trip("HTTP 412", code=412, minutes=5)
    assert again.paused_until == first.paused_until

    # 同样的默认时长再撞一次只会等于或更晚，绝不会倒退。
    clock.advance(10)
    later = store.trip("HTTP 429", code=429)
    assert later.paused_until >= again.paused_until
    assert later.reason == "HTTP 429"


def test_explicit_now_argument_wins_over_clock(tmp_path) -> None:
    store = make_store(tmp_path)  # 假时钟停在 1_000_000

    state = store.trip("HTTP 403", code=403, now=100.0)

    assert state.paused_until == 100.0 + 1800
    store.check(now=1900.0)  # 已到期
    with pytest.raises(ToolError):
        store.check(now=100.0)


# ------------------------------------------------------------------ resume


def test_resume_clears_pause(tmp_path) -> None:
    clock = FakeClock()
    store = make_store(tmp_path, clock)
    store.trip("验证码", code=5)

    store.resume()

    store.check()  # 不抛
    status = store.status()
    assert status["paused"] is False
    assert status["paused_until"] == 0.0
    assert status["reason"] == ""
    assert status["code"] == 0

    raw = json.loads(store.path.read_text(encoding="utf-8"))
    assert raw["paused_until"] == 0.0
    assert raw["reason"] == ""


# ------------------------------------------------------------------ 坏状态 / 持久化


def test_corrupt_json_loads_as_empty_state(tmp_path) -> None:
    store = make_store(tmp_path)
    store.path.write_text("{not json", encoding="utf-8")

    store.check()  # 不炸
    assert store.load() == BreakerState()


def test_non_dict_json_loads_as_empty_state(tmp_path) -> None:
    store = make_store(tmp_path)
    store.path.write_text("[1, 2, 3]", encoding="utf-8")

    store.check()
    assert store.load() == BreakerState()


def test_save_is_atomic_and_reloadable(tmp_path) -> None:
    clock = FakeClock()
    store = make_store(tmp_path, clock)
    state = store.trip("HTTP 403", code=403)

    # 原子写完成后不应留下临时文件。
    assert not (tmp_path / "breaker.json.tmp").exists()

    raw = json.loads(store.path.read_text(encoding="utf-8"))
    assert raw == {
        "paused_until": state.paused_until,
        "reason": "HTTP 403",
        "code": 403,
        "tripped_at": state.tripped_at,
    }

    # 新建一个 store 重新 load：状态能跨进程读回，且照样拦。
    reloaded = BreakerStore(store.path, clock=clock)
    assert reloaded.load() == state
    with pytest.raises(ToolError) as excinfo:
        reloaded.check()
    assert excinfo.value.code == RISK_PAUSED


def test_parent_directory_is_created(tmp_path) -> None:
    store = BreakerStore(tmp_path / "nested" / "deep" / "breaker.json")

    store.trip("HTTP 403", code=403)

    assert store.path.is_file()
    assert BreakerStore(store.path).load().code == 403


def test_unknown_or_bad_fields_are_tolerated(tmp_path) -> None:
    store = make_store(tmp_path)
    store.path.write_text(
        json.dumps({"paused_until": "not-a-number", "reason": None, "code": "x"}),
        encoding="utf-8",
    )

    state = store.load()
    assert state.paused_until == 0.0
    assert state.reason == ""
    assert state.code == 0
    store.check()


# ------------------------------------------------------------------ 环境变量


def test_env_minutes_overrides_default(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TIEBA_BREAKER_MINUTES", "7")
    clock = FakeClock()
    store = make_store(tmp_path, clock)

    assert store.minutes == 7
    store.trip("HTTP 429", code=429)
    assert store.status()["retry_after"] == 7 * 60


@pytest.mark.parametrize("raw", ["abc", "0", "-3", ""])
def test_invalid_env_minutes_is_ignored(tmp_path, monkeypatch, raw) -> None:
    monkeypatch.setenv("TIEBA_BREAKER_MINUTES", raw)
    store = BreakerStore(tmp_path / "breaker.json", minutes=12, clock=FakeClock())

    # 非法值忽略 -> 回落构造参数（12），不是硬编码 30。
    assert store.minutes == 12
