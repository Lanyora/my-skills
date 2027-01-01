"""日志：只写 stderr。

``bili tool`` 的 stdout 是机器可读的工具结果，任何一行多余输出都会破坏管道消费。
"""

from __future__ import annotations

import logging
import sys

_CONFIGURED = False


def setup(level: str = "INFO") -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger("bili_cli")
    root.addHandler(handler)
    root.setLevel(level.upper())
    root.propagate = False
    _CONFIGURED = True


def get(name: str) -> logging.Logger:
    return logging.getLogger(f"bili_cli.{name}")
