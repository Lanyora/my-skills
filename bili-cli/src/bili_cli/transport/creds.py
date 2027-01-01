"""凭证：原子落盘、换行注入校验。

M0 只负责读写；把 dict 变成 SDK Credential 是 L2 的事（L1 不认识 SDK）。
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from ..kernel import config


@dataclass
class Credential:
    sessdata: str = ""
    bili_jct: str = ""
    buvid3: str = ""
    dedeuserid: str = ""
    ac_time_value: str = ""

    def cookie(self) -> dict[str, str]:
        return {
            k: v
            for k, v in asdict(self).items()
            if v
        }


class CredentialStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or config.cred_path()

    def load(self) -> Credential | None:
        if not self.path.exists():
            return None
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return Credential(**{k: str(data.get(k, "")) for k in Credential.__dataclass_fields__})

    def is_logged_in(self) -> bool:
        cred = self.load()
        return bool(cred and cred.bili_jct and cred.sessdata)

    def save(self, cred: Credential) -> None:
        payload = {k: v for k, v in asdict(cred).items()}
        for key, value in payload.items():
            if "\n" in value or "\r" in value:
                raise ValueError(f"凭证字段 {key} 含换行，疑似注入")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
