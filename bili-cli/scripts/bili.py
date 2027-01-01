#!/usr/bin/env python3
"""bili-cli Skill 便携入口。

把技能包内的 ../src 放到 sys.path 最前面，然后调用 bili_cli.cli.main()。
不依赖 `pip install` 本包；运行 CLI 只需要 bilibili-api-python 与 jieba，
"""

from __future__ import annotations

import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
SRC = SKILL_ROOT / "src"
sys.path.insert(0, str(SRC))

from bili_cli.cli import main  # noqa: E402  # 必须先把 src 放进 sys.path

if __name__ == "__main__":
    raise SystemExit(main())
