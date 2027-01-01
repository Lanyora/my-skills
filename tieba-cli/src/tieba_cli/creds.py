"""凭据读写。

默认位置为 ``<配置目录>/credentials.json``（见 :func:`tieba_cli.config.config_dir`），
可用 ``TIEBA_CREDENTIALS`` 覆盖。

安全约束：任何日志、异常、命令返回都不得出现凭据原文；对外只暴露
``前 4 位 + 长度``（见 :meth:`Credentials.masked`）。
"""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import Settings
from .errors import ToolError


def mask(secret: str) -> str:
    """返回可安全展示的凭据摘要（前 4 位 + 长度）。"""

    if not secret:
        return ""
    head = secret[:4]
    return f"{head}…(len={len(secret)})"


@dataclass(slots=True)
class Credentials:
    """凭据文件的内存表示。"""

    version: int = 1
    bduss: str = ""
    stoken: str = ""
    tb_token: str = ""
    preferred: dict[str, str] = field(default_factory=lambda: {"comment": "claw", "like": "claw"})
    updated_at: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Credentials":
        preferred = data.get("preferred")
        if not isinstance(preferred, dict):
            preferred = {"comment": "claw", "like": "claw"}
        return cls(
            version=int(data.get("version") or 1),
            bduss=str(data.get("bduss") or ""),
            stoken=str(data.get("stoken") or ""),
            tb_token=str(data.get("tb_token") or ""),
            preferred={str(k): str(v) for k, v in preferred.items()},
            updated_at=str(data.get("updated_at") or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    # ---- 通道状态 ----

    @property
    def claw_ready(self) -> bool:
        """官方 Agent 通道（写）是否就绪。"""

        return bool(self.tb_token)

    @property
    def bduss_ready(self) -> bool:
        """BDUSS 通道（读增强 / 任意吧写）是否就绪。"""

        return bool(self.bduss)

    @property
    def secrets(self) -> list[str]:
        """所有非空凭据原文，供出站脱敏闸做子串匹配（不外泄、不打日志）。"""

        return [value for value in (self.bduss, self.stoken, self.tb_token) if value]

    @property
    def read_ready(self) -> bool:
        """只读通道是否可用：匿名即可用，恒为真。"""

        return True

    def masked(self) -> dict[str, Any]:
        """对外可展示的凭据摘要，绝不含原文。"""

        return {
            "bduss": mask(self.bduss) if self.bduss else "",
            "stoken": mask(self.stoken) if self.stoken else "",
            "tb_token": mask(self.tb_token) if self.tb_token else "",
            "preferred": dict(self.preferred),
            "updated_at": self.updated_at,
        }


@dataclass(slots=True)
class CredentialsStore:
    """凭据文件的读取与原子写入。"""

    path: Path

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> "CredentialsStore":
        settings = settings or Settings.from_env()
        return cls(settings.credentials_path)

    def exists(self) -> bool:
        return self.path.is_file()

    def load(self) -> Credentials:
        """读取凭据；文件不存在或损坏时返回空凭据（不抛异常）。

        环境变量 ``TIEBA_TB_TOKEN`` / ``TIEBA_BDUSS`` / ``TIEBA_STOKEN``
        可覆盖文件内容——用于凭据目录不可写、或不想落盘的场景。
        """

        credentials = Credentials()
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = None
            if isinstance(raw, dict):
                credentials = Credentials.from_dict(raw)

        env = os.environ
        if env.get("TIEBA_TB_TOKEN"):
            credentials.tb_token = env["TIEBA_TB_TOKEN"].strip()
        if env.get("TIEBA_BDUSS"):
            credentials.bduss = env["TIEBA_BDUSS"].strip()
        if env.get("TIEBA_STOKEN"):
            credentials.stoken = env["TIEBA_STOKEN"].strip()
        return credentials

    def save(self, credentials: Credentials) -> None:
        """原子写入：临时文件 + ``os.replace``；失败则退化为直接覆盖。

        注意：不要用 ``tempfile.mkstemp``——目标目录不可写时它会在内部
        重试近万次，表现为"卡死"。这里自己控制重试次数并在失败时快速报错。
        """

        credentials.updated_at = datetime.now().astimezone().isoformat(timespec="seconds")
        payload = json.dumps(credentials.to_dict(), ensure_ascii=False, indent=2)
        self.path.parent.mkdir(parents=True, exist_ok=True)

        last_error: Exception | None = None
        for _ in range(3):
            tmp = self.path.parent / f".credentials-{secrets.token_hex(6)}.json"
            try:
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.path)
                return
            except OSError as err:
                last_error = err
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                if isinstance(err, PermissionError):
                    break

        try:  # 退化为直接覆盖：非原子，但至少能写进去
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(payload)
        except OSError as err:
            raise ToolError(
                "CRED_WRITE_FAILED",
                f"无法写入凭据文件 {self.path}：{err.strerror or err}",
                retryable=False,
                details={"path": str(self.path)},
            ) from (last_error or err)

        if os.name != "nt":
            try:  # Windows 上跳过 chmod
                self.path.chmod(0o600)
            except OSError:  # pragma: no cover - 尽力而为
                pass

    def status(self) -> dict[str, Any]:
        """``tieba auth status`` 的数据源。"""

        creds = self.load()
        channels = {
            "claw": "ready" if creds.claw_ready else "missing",
            "bduss": "ready" if creds.bduss_ready else "missing",
            "read": "ready" if creds.read_ready else "missing",
        }
        return {
            "credentials_path": str(self.path),
            "credentials_present": self.exists(),
            # 顶层同时保留 claw/bduss/read，方便人直接读。
            "channels": channels,
            **channels,
            "masked": creds.masked(),
        }

    def import_credentials(
        self, *, tb_token: str = "", bduss: str = "", stoken: str = ""
    ) -> dict[str, Any]:
        """导入凭据并原子写盘（空字符串表示不覆盖该字段）。

        返回 :meth:`status`，调用方只能看到打码后的摘要。
        """

        credentials = self.load()
        if tb_token:
            credentials.tb_token = tb_token.strip()
        if bduss:
            credentials.bduss = bduss.strip()
        if stoken:
            credentials.stoken = stoken.strip()
        self.save(credentials)
        return self.status()
