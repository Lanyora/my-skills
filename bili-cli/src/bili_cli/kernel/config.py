"""配置：TOML 读取 + 默认值 + 数据目录解析。

环境变量只覆盖数据目录与文件路径；配置值来自 ``config.toml``，缺省用内置默认值。
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path


def data_dir() -> Path:
    override = os.environ.get("BILI_CLI_HOME")
    if override:
        return Path(override)
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / ".config"
    return base / "bili-cli"


def config_path() -> Path:
    override = os.environ.get("BILI_CLI_CONFIG")
    return Path(override) if override else data_dir() / "config.toml"


def db_path() -> Path:
    override = os.environ.get("BILI_CLI_DB")
    return Path(override) if override else data_dir() / "state.db"


def cred_path() -> Path:
    return data_dir() / "credential.json"


@dataclass
class TransportConfig:
    min_interval: float = 0.8          # 两次请求最小间隔（秒）
    read_per_hour: int = 600
    read_per_day: int = 3000
    write_per_hour: int = 12
    write_per_day: int = 30
    timeout: float = 20.0


@dataclass
class WriteConfig:
    mode: str = "auto"                 # auto | preview | queue | off
    allowed_actions: tuple[str, ...] = ()
    idempotency_window_s: int = 300
    verify_after_write: bool = True


@dataclass
class AuditConfig:
    call_log_days: int = 90


@dataclass
class Config:
    transport: TransportConfig = field(default_factory=TransportConfig)
    write: WriteConfig = field(default_factory=WriteConfig)
    audit: AuditConfig = field(default_factory=AuditConfig)


def _apply(section_obj: object, data: dict) -> None:
    known = {f.name for f in fields(section_obj)}
    for key, value in data.items():
        if key in known:
            setattr(section_obj, key, value)


def load(path: Path | None = None) -> Config:
    cfg = Config()
    target = path or config_path()
    if not target.exists():
        return cfg
    with target.open("rb") as fh:
        raw = tomllib.load(fh)
    for name in ("transport", "write", "audit", "brief"):
        section = raw.get(name)
        if isinstance(section, dict):
            _apply(getattr(cfg, name), section)
    return cfg
