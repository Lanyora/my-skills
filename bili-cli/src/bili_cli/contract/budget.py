"""structuredContent 的预算：超限时逐级截断列表，而不是整包丢给客户端。

text 有 20000 字符兜底，structuredContent 之前没有——`detail=full` 的弹幕
能把 12 万字符原样送出去。这里保证两条通道都受同一个上限约束。
"""

from __future__ import annotations

import json
from typing import Any

STRUCT_BUDGET = 30000  # 字符，约 7.5k token


def _longest_list(node: Any, limit: int = 6) -> tuple[dict[str, Any], str] | None:
    """找到最长的 list 字段（广度优先，最多下探 limit 层）。"""
    best: tuple[dict[str, Any], str] | None = None
    best_len = -1
    queue: list[tuple[Any, int]] = [(node, 0)]
    while queue:
        current, depth = queue.pop(0)
        if depth > limit:
            continue
        if isinstance(current, dict):
            for key, value in current.items():
                if key in ("steps", "missing"):  # 决策轨迹很小，不靠截它省预算
                    continue
                if isinstance(value, list) and value and len(value) > best_len:
                    best, best_len = (current, key), len(value)
                elif isinstance(value, dict):
                    queue.append((value, depth + 1))
                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            queue.append((item, depth + 1))
        elif isinstance(current, list):
            for item in current:
                if isinstance(item, dict):
                    queue.append((item, depth + 1))
    return best


def _longest_string(node: Any, limit: int = 6) -> tuple[dict[str, Any], str, int] | None:
    """找不到可截的列表时，退而截最长的字符串字段（如 points.text）。"""
    best: tuple[dict[str, Any], str, int] | None = None
    queue: list[tuple[Any, int]] = [(node, 0)]
    while queue:
        current, depth = queue.pop(0)
        if depth > limit:
            continue
        if isinstance(current, dict):
            for key, value in current.items():
                if isinstance(value, str) and (best is None or len(value) > best[2]):
                    best = (current, key, len(value))
                elif isinstance(value, (dict, list)):
                    queue.append((value, depth + 1))
        elif isinstance(current, list):
            for item in current:
                if isinstance(item, (dict, list)):
                    queue.append((item, depth + 1))
    return best


def _sync_counters(parent: dict[str, Any], key: str, items: list[Any]) -> None:
    """截断列表后，把同一层的派生计数改成实际值，避免 shown=100 但 items=25。"""
    if key == "items" and isinstance(parent.get("shown"), int):
        parent["shown"] = len(items)
    if key == "segments" and isinstance(parent.get("shown_chars"), int):
        parent["shown_chars"] = sum(
            len(str(i.get("text", ""))) for i in items if isinstance(i, dict)
        )


def fit(payload: Any, budget: int = STRUCT_BUDGET) -> tuple[Any, bool]:
    """把 payload 压到 budget 以内；返回 (payload, 是否截断)。"""
    try:
        size = len(json.dumps(payload, ensure_ascii=False))
    except (TypeError, ValueError):
        return payload, False
    if size <= budget:
        return payload, False

    for _ in range(20):
        target = _longest_list(payload)
        if target is None:
            # 没有列表可截：截最长的字符串，避免把 steps/missing 等清空后仍超预算
            string_target = _longest_string(payload)
            if string_target is None:
                break
            parent, key, length = string_target
            overshoot = size - budget + 200
            parent[key] = parent[key][: max(0, length - overshoot)] + "…"
            parent["truncated"] = True
            break
        parent, key = target
        items = parent[key]
        if len(items) <= 1:
            parent[key] = []
        else:
            parent[key] = items[: max(1, len(items) // 2)]
        parent["truncated"] = True
        _sync_counters(parent, key, parent[key])
        size = len(json.dumps(payload, ensure_ascii=False))
        if size <= budget:
            return payload, True

    return payload, True
