"""配置与运行参数。

默认配置目录为平台标准位置下的 ``tieba-cli``：
Windows 用 ``%APPDATA%``，其他系统用 ``$XDG_CONFIG_HOME``（缺省 ``~/.config``）。
可用 ``TIEBA_CONFIG_DIR`` 整体改目录；凭据与熔断状态还各有独立环境变量覆盖。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

APP_DIR = "tieba-cli"
#: 匿名 App 接口（tiebac.baidu.com）的传输协议；部分网络下 https 不通，默认 http。
APP_SCHEME_ENV = "TIEBA_APP_SCHEME"
#: ``auto`` = 交给操作系统选择（AF_UNSPEC）；``ipv4`` = 强制 AF_INET。
IP_FAMILY_ENV = "TIEBA_IP_FAMILY"


def config_dir() -> Path:
    """返回配置目录；``TIEBA_CONFIG_DIR`` 优先。"""

    raw = os.environ.get("TIEBA_CONFIG_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    if os.name == "nt":
        base = os.environ.get("APPDATA", "").strip()
        root = Path(base) if base else Path.home() / "AppData" / "Roaming"
    else:
        base = os.environ.get("XDG_CONFIG_HOME", "").strip()
        root = Path(base) if base else Path.home() / ".config"
    return root / APP_DIR


def default_credentials_path() -> Path:
    return config_dir() / "credentials.json"


def default_breaker_path() -> Path:
    return config_dir() / "breaker.json"


def _env_path(name: str, fallback: Path) -> Path:
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser() if raw else fallback


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


@dataclass(frozen=True, slots=True)
class Settings:
    """一次进程生命周期内不变的配置。"""

    credentials_path: Path = field(default_factory=default_credentials_path)
    breaker_path: Path = field(default_factory=default_breaker_path)
    app_scheme: str = "http"
    ip_family: str = "auto"
    http_timeout: float = 12.0
    hot_timeout: float = 8.0
    retry_attempts: int = 2
    forum_cache_ttl: float = 300.0

    @classmethod
    def from_env(cls) -> "Settings":
        raw_scheme = os.environ.get(APP_SCHEME_ENV, "http").strip().lower()
        scheme = raw_scheme if raw_scheme in {"http", "https"} else "http"

        raw_family = os.environ.get(IP_FAMILY_ENV, "auto").strip().lower()
        family = raw_family if raw_family in {"auto", "ipv4"} else "auto"

        return cls(
            credentials_path=_env_path("TIEBA_CREDENTIALS", default_credentials_path()),
            breaker_path=_env_path("TIEBA_BREAKER_STATE", default_breaker_path()),
            app_scheme=scheme,
            ip_family=family,
            http_timeout=_env_float("TIEBA_HTTP_TIMEOUT", 12.0),
            hot_timeout=_env_float("TIEBA_HOT_TIMEOUT", 8.0),
            retry_attempts=int(_env_float("TIEBA_RETRY", 2)),
            forum_cache_ttl=_env_float("TIEBA_FORUM_CACHE_TTL", 300.0),
        )
