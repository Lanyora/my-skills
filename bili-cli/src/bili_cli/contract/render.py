"""L4 渲染流水线：select → transform → cap → render → guard。

输入是 L2 的领域模型，输出是给模型读的结构化 dict 与文本。
这里允许裁剪、排序、分桶、打码；L2 一律不做。
"""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any

from . import guard
from .detail import CAPS, Detail

# ---------- 基元 ----------


def cap_text(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit] + "…"


def _obj(value: Any) -> dict[str, Any]:
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if hasattr(value, "__dataclass_fields__"):
        return asdict(value)
    return dict(value)


# ---------- 视频 ----------


def video(v: Any, detail: Detail) -> dict[str, Any]:
    data = {
        "bvid": v.bvid,
        "aid": v.aid,
        "cid": v.cid,
        "title": v.title,
        "owner": {"mid": v.owner.mid, "name": v.owner.name},
        "duration": v.duration,
        "pubdate": v.pubdate,
        "stat": _obj(v.stat),
        "pages_count": len(v.pages),
    }
    if detail is Detail.BRIEF:
        data["desc"] = cap_text(v.desc, CAPS["desc_brief"])
    elif detail is Detail.STANDARD:
        data["desc"] = cap_text(v.desc, CAPS["desc_standard"])
        data["pages"] = [_obj(p) for p in v.pages[:10]]
    else:
        data["desc"] = v.desc
        data["pages"] = [_obj(p) for p in v.pages]
    return data


def subtitle(s: Any, detail: Detail, max_chars: int = 0) -> dict[str, Any]:
    total_chars = sum(len(seg.text) for seg in s.segments)
    total_segments = len(s.segments)

    if detail is Detail.BRIEF:
        # brief 给连续正文，不给逐段 JSON：段对象的键名开销会让 2k 字膨胀成 12k
        limit = min(max_chars or CAPS["subtitle_brief"], CAPS["subtitle_brief"])
        lines: list[str] = []
        used = 0
        for seg in s.segments:
            if used + len(seg.text) > limit:
                break
            lines.append(seg.text)
            used += len(seg.text)
        return {
            "lang": s.lang,
            "tracks": [t.lan for t in s.tracks],
            "total_segments": total_segments,
            "total_chars": total_chars,
            "shown_chars": used,
            "truncated": used < total_chars,
            "text": "\n".join(lines),
        }

    if detail is Detail.STANDARD:
        limit = min(max_chars or CAPS["subtitle_standard"], CAPS["subtitle_standard"])
        max_segments = 300
    else:  # FULL：给全部，不受 max_chars 默认值限制
        limit = total_chars
        max_segments = total_segments
    shown: list[dict[str, Any]] = []
    used = 0
    for seg in s.segments:
        if used + len(seg.text) > limit or len(shown) >= max_segments:
            break
        shown.append(seg.to_dict())
        used += len(seg.text)
    return {
        "lang": s.lang,
        "tracks": [t.lan for t in s.tracks],
        "total_segments": total_segments,
        "total_chars": total_chars,
        "shown_chars": used,
        "truncated": len(shown) < total_segments,
        "segments": shown,
    }


def danmaku_buckets(
    items: list[Any], *, bucket: int = 30, top: int = 5, samples: int = 3, notice: str = ""
) -> dict[str, Any]:
    bucket = max(bucket, 5)
    groups: dict[int, list[Any]] = {}
    for item in items:
        groups.setdefault(int(item.t // bucket), []).append(item)

    # 简单刷屏过滤：同一句占比 > 30% 且总数 ≥ 20，就从代表样本里剔除
    counts: dict[str, int] = {}
    for item in items:
        key = item.text.strip()
        counts[key] = counts.get(key, 0) + 1
    spam = {
        text
        for text, n in counts.items()
        if len(items) >= 20 and n / len(items) > 0.3
    } if items else set()

    buckets = []
    for index, group in groups.items():
        seen: list[str] = []
        for item in group:
            text = item.text.strip()
            if text and text not in seen and text not in spam:
                seen.append(text)
            if len(seen) >= samples:
                break
        buckets.append(
            {
                "start": index * bucket,
                "end": (index + 1) * bucket,
                "count": len(group),
                "samples": seen,
            }
        )
    buckets.sort(key=lambda b: b["count"], reverse=True)
    return {
        "notice": notice,
        "total": len(items),
        "bucket_seconds": bucket,
        "spam_removed": len(spam),
        "hot": buckets[: max(top, 1)],
    }


def danmaku_raw(items: list[Any], max_items: int) -> list[dict[str, Any]]:
    return [
        {"t": round(item.t, 3), "text": item.text, "mode": item.mode, "color": item.color}
        for item in items[: max(max_items, 0)]
    ]


def comments(page: Any, detail: Detail, max_items: int) -> dict[str, Any]:
    limit = CAPS["comment_brief"] if detail is Detail.BRIEF else CAPS["comment_standard"]
    if detail is Detail.FULL:
        limit = 0
    items = []
    for c in page.items[: max(max_items, 0)]:
        item = {
            "rpid": c.rpid,
            "author": guard.mask_name(c.name),
            "mid": guard.mask_mid(c.mid),
            "text": cap_text(c.text, limit) if limit else c.text,
            "like": c.like,
            "replies": c.replies,
            "ctime": c.ctime,
        }
        items.append(item)
    return {
        "notice": guard.BANNER,
        "oid": page.oid,
        "page": page.page,
        "total": page.total,
        "sort": page.sort,
        "has_more": page.has_more,
        "shown": len(items),
        "items": items,
    }


def related(items: list[Any], max_items: int) -> dict[str, Any]:
    return {
        "items": [
            {
                "bvid": v.bvid,
                "title": v.title,
                "mid": v.owner_mid,
                "owner": v.owner_name,
                "view": v.view,
                "duration": v.duration,
            }
            for v in items[: max(max_items, 0)]
        ]
    }


def ai(summary: Any) -> dict[str, Any]:
    return {
        "notice": guard.BANNER,
        "summary": summary.summary,
        "outline": summary.outline,
        "type": summary.result_type,
    }


# ---------- M7：故事板 / 章节 / 楼中楼 ----------
# 裁剪上限统一放 contract/detail.py 的 CAPS（同一语义只留一处）；
# FRAME_SAMPLES 是采样条数，不是裁剪上限，所以留在这一层。

FRAME_SAMPLES = 12
CHAPTER_LIMITS = {
    Detail.BRIEF: CAPS["chapter_brief"],
    Detail.STANDARD: CAPS["chapter_standard"],
    Detail.FULL: None,
}
PARTS_LIMITS = {
    Detail.BRIEF: 0,
    Detail.STANDARD: CAPS["parts_standard"],
    Detail.FULL: CAPS["parts_full"],
}
# 楼中楼正文上限直接复用一级评论的 comment_brief / comment_standard
THREAD_LIMITS = {
    Detail.BRIEF: (CAPS["thread_brief_items"], CAPS["comment_brief"]),
    Detail.STANDARD: (CAPS["thread_standard_items"], CAPS["comment_standard"]),
    Detail.FULL: (CAPS["thread_full_items"], 0),
}
ROOT_TEXT_LIMITS = {
    Detail.BRIEF: CAPS["root_text_brief"],
    Detail.STANDARD: CAPS["root_text_standard"],
    Detail.FULL: 0,
}


def _frame_position(grid: Any, index: int) -> tuple[int, int, int, list[int]]:
    """帧 i 的定位：sprite=i//tiles, row=(i%tiles)//x, col=i%x；返回 (sprite,row,col,box)。"""
    x_len = grid.x_len or 1
    tiles = grid.tiles or 1
    sprite = index // tiles
    row = (index % tiles) // x_len
    col = index % x_len
    box = [
        col * grid.tile_w,
        row * grid.tile_h,
        (col + 1) * grid.tile_w,
        (row + 1) * grid.tile_h,
    ]
    return sprite, row, col, box


def _sample_frames(fs: Any, count: int) -> list[dict[str, Any]]:
    """按**索引**等距取样，不按时间算（index 不等间隔，按 i*interval 推会错位）。"""
    total = len(fs.times)
    if total == 0:
        return []
    if total <= count:
        indices = list(range(total))
    else:
        indices = []
        for k in range(count):
            i = round(k * (total - 1) / (count - 1))
            if not indices or indices[-1] != i:
                indices.append(i)
    out = []
    for i in indices:
        sprite, row, col, _ = _frame_position(fs.grid, i)
        out.append(
            {"i": i, "t": fs.times[i], "sprite": sprite, "row": row, "col": col}
        )
    return out


def frames(fs: Any, detail: Detail) -> dict[str, Any]:
    """封面 + 故事板 sprites。任何档位都不返回图片字节，只给 URL 与定位。"""
    grid = fs.grid
    payload: dict[str, Any] = {
        "notice": guard.BANNER,
        "bvid": fs.bvid,
        "cid": fs.cid,
        "page": fs.page,
        "cover": fs.cover,
        "duration": fs.duration,
        "frame_count": len(fs.times),
        "grid": {
            "x": grid.x_len,
            "y": grid.y_len,
            "tile_w": grid.tile_w,
            "tile_h": grid.tile_h,
            "tiles": grid.tiles,
        },
        "sprites": list(fs.sprites),
        "storyboard_missing": fs.storyboard_missing,
    }
    if fs.storyboard_missing:
        payload["next"] = "该视频没有故事板，只能用封面；付费/专属视频可能没有故事板"
        return payload

    if detail is Detail.FULL:
        # 263 帧用 CSV 而不是 JSON 数组：约 1.1KB vs 1.35KB
        payload["frames"] = {"times": ",".join(str(t) for t in fs.times)}
        return payload

    sampled = _sample_frames(fs, FRAME_SAMPLES)
    if detail is Detail.STANDARD:
        payload["frames"] = {"sampled": sampled}
        return payload

    # brief：不给帧表，只给第 0 帧的定位示例（公式在工具 description 里）
    if sampled:
        first = sampled[0]
        _, _, _, box = _frame_position(grid, first["i"])
        payload["example"] = {**first, "box": box}
    return payload


def chapters(cs: Any, detail: Detail) -> dict[str, Any]:
    """章节/时间轴。空章节不是错误，必须给出路（分P 列表 / video_info）。"""
    limit = CHAPTER_LIMITS[detail]
    rows: list[dict[str, Any]] = []
    for chapter in cs.chapters[:limit] if limit is not None else cs.chapters:
        row: dict[str, Any] = {
            "from": chapter.from_s,
            "to": chapter.to_s,
            "content": chapter.content,
        }
        if detail is not Detail.BRIEF and chapter.img:
            row["img"] = chapter.img
        if detail is Detail.FULL:
            row["type"] = chapter.type  # type 语义未证实，只在 full 原样透出
        rows.append(row)

    parts_limit = PARTS_LIMITS[detail]
    payload: dict[str, Any] = {
        "notice": guard.BANNER,
        "bvid": cs.bvid,
        "cid": cs.cid,
        "page": cs.page,
        "duration": cs.duration,
        "has_chapters": cs.has_chapters,
        "chapters": rows,
        "parts_count": len(cs.parts),
    }
    if parts_limit:
        payload["parts"] = [
            {"page": p.page, "cid": p.cid, "part": p.part, "duration": p.duration}
            for p in cs.parts[:parts_limit]
        ]
    if len(rows) < len(cs.chapters) or (parts_limit and len(cs.parts) > parts_limit):
        payload["truncated"] = True
    if not cs.has_chapters:
        payload["next"] = (
            f"该分P 没有章节标记；若想看结构改用 video_info 的分P 列表（{len(cs.parts)} 个分P）"
        )
    return payload


def _thread_comment(c: Any, limit: int) -> dict[str, Any]:
    return {
        "rpid": c.rpid,
        "parent": c.parent,
        "author": guard.mask_name(c.name),
        "mid": guard.mask_mid(c.mid),
        "text": cap_text(c.text, limit) if limit else c.text,
        "like": c.like,
        "ctime": c.ctime,
    }


def thread(tree: Any, detail: Detail) -> dict[str, Any]:
    """楼中楼整树：打码 + 按档裁剪，并显式交代拿全没拿全。"""
    max_items, text_limit = THREAD_LIMITS[detail]
    root_limit = ROOT_TEXT_LIMITS[detail]

    shown = tree.items[:max_items]
    items = [_thread_comment(c, text_limit) for c in shown]

    root = None
    if tree.root is not None:
        root = {
            "rpid": tree.root.rpid,
            "author": guard.mask_name(tree.root.name),
            "mid": guard.mask_mid(tree.root.mid),
            "text": cap_text(tree.root.text, root_limit) if root_limit else tree.root.text,
            "like": tree.root.like,
            "replies": tree.root.replies,
            "ctime": tree.root.ctime,
        }

    payload: dict[str, Any] = {
        "notice": guard.BANNER,
        "oid": tree.oid,
        "root_rpid": tree.root_rpid,
        "total": tree.total,
        "page": tree.page,
        "size": tree.size,
        "has_more": tree.has_more,
        "truncated": tree.truncated or len(shown) < len(tree.items),
        "pages_fetched": tree.pages_fetched,
        "read_only": tree.read_only,
        "shown": len(items),
        "root": root,
        "items": items,
    }

    hints: list[str] = []
    # 上游对「树内任意子评论的 rpid」都返回整棵树，不报错：只能靠 root.rpid 反查
    mismatch = bool(root and root["rpid"] and tree.root_rpid and root["rpid"] != tree.root_rpid)
    payload["root_mismatch"] = mismatch
    if mismatch:
        hints.append(
            "传入的 rpid 不是根评论（root.rpid 才是真楼主），对照 root 时请用 root.rpid"
        )

    fetched = (tree.page - 1) * tree.size + len(tree.items)
    remaining = max(tree.total - fetched, 0)
    if remaining:
        hints.append(
            f"还有 {remaining} 条没取；用 page={tree.page + tree.pages_fetched} 续取"
        )
    if hints:
        payload["next"] = "；".join(hints)
    return payload


# ---------- 用户 ----------


def user_profile(p: Any) -> dict[str, Any]:
    return {
        "mid": p.mid,
        "name": p.name,
        "level": p.level,
        "sign": cap_text(p.sign, 200),
        "follower": p.follower,
        "following": p.following,
        "official": p.official,
        "vip": p.vip,
    }


def user_videos(page: Any, max_items: int) -> dict[str, Any]:
    return {
        "page": page.page,
        "total": page.total,
        "items": [
            {
                "bvid": v.bvid,
                "title": v.title,
                "view": v.view,
                "danmaku": v.danmaku,
                "duration": v.duration,
                "pubdate": v.pubdate,
            }
            for v in page.items[: max(max_items, 0)]
        ],
    }


# ---------- 发现 ----------


def search(items: list[Any], max_items: int) -> dict[str, Any]:
    return {
        "items": [
            {
                "bvid": x.bvid,
                "title": x.title,
                "author": x.author,
                "mid": x.mid,
                "play": x.play,
                "duration": x.duration,
                "pubdate": x.pubdate,
            }
            for x in items[: max(max_items, 0)]
        ]
    }


def hot(items: list[Any], max_items: int) -> dict[str, Any]:
    return {
        "items": [
            {
                "bvid": x.bvid,
                "title": x.title,
                "mid": x.owner_mid,
                "owner": x.owner_name,
                "view": x.view,
                "duration": x.duration,
            }
            for x in items[: max(max_items, 0)]
        ]
    }


def rank(items: list[Any], max_items: int) -> dict[str, Any]:
    return {"items": [{"bvid": x.bvid, "title": x.title, "owner": x.owner_name, "view": x.view}
                      for x in items[: max(max_items, 0)]]}


# ---------- 我的 ----------


def favorites(items: list[Any], max_items: int) -> dict[str, Any]:
    return {
        "items": [
            {"media_id": f.media_id, "title": f.title, "count": f.count}
            for f in items[: max(max_items, 0)]
        ]
    }


def favorite_folders(items: list[Any], max_items: int) -> dict[str, Any]:
    return {
        "folders": [
            {"media_id": f.media_id, "title": f.title, "count": f.count,
             "fav_state": f.fav_state}
            for f in items[: max(max_items, 0)]
        ],
        "count": len(items),
        "next": "用 favorite_add 传 media_id 收藏；不传则用第一个收藏夹",
    }


def _date(ts: int) -> str:
    if not ts:
        return ""
    from datetime import datetime

    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d")
    except (OSError, ValueError):
        return ""


def favorite_items(items: list[Any], max_items: int, *, detail: "Detail" = Detail.STANDARD) -> dict[str, Any]:
    intro_cap = 40 if detail is Detail.BRIEF else 120
    return {
        "items": [
            {"bvid": x.bvid, "title": x.title, "upper": x.upper, "view": x.view,
             "duration": x.duration,
             "fav_time": x.fav_time, "fav_date": _date(x.fav_time),
             "pub_date": _date(x.pubtime),
             "intro": (x.intro[: intro_cap - 1] + "…") if len(x.intro) > intro_cap else x.intro}
            for x in items[: max(max_items, 0)]
        ]
    }


def history(items: list[Any], max_items: int) -> dict[str, Any]:
    return {
        "items": [
            {"bvid": x.bvid, "title": x.title, "author": x.author,
             "view_at": x.view_at, "progress": x.progress, "duration": x.duration}
            for x in items[: max(max_items, 0)]
        ]
    }


# ---------- 文本 ----------


def to_text(name: str, payload: dict[str, Any]) -> str:
    # 横幅只在文本顶部出现一次；structuredContent 里已经带 notice，序列化时去掉，避免重复
    body_payload = (
        {k: v for k, v in payload.items() if k != "notice"}
        if isinstance(payload, dict)
        else payload
    )
    body = json.dumps(body_payload, ensure_ascii=False, indent=2)
    notice = guard.notice_for(name)
    text = f"{notice}\n{body}" if notice else body
    limit = CAPS["text_total"]
    if len(text) > limit:
        text = text[:limit] + "\n…(已截断)"
    return text


# ---------- L3 用例的输出 ----------

STEP_TEXT = {
    "subtitle": "用字幕作为主素材",
    "ai_fallback": "无可用字幕，退到站内 AI 总结",
    "audience_fallback": "无可用字幕与 AI 总结，退到弹幕+评论",
    "none": "素材不足，只有元信息",
    "danmaku": "有弹幕",
    "comments": "有评论",
}


def _steps_text(codes: list[str]) -> list[str]:
    return [STEP_TEXT.get(code, code) for code in codes]


def _subtitle_text(sub: Any, limit: int | None) -> tuple[str, int]:
    """把字幕段落拼成连续正文；limit=None 表示全量。"""
    lines: list[str] = []
    used = 0
    for seg in sub.segments:
        if limit is not None and used + len(seg.text) > limit:
            break
        lines.append(seg.text)
        used += len(seg.text)
    return "\n".join(lines), used


def _brief_caps(detail: Detail) -> tuple[int | None, int, int, int]:
    """(字幕字数, 热区条数, 每桶样本, 评论条数)"""
    if detail is Detail.BRIEF:
        return 600, 3, 2, 2
    if detail is Detail.STANDARD:
        return 2000, 5, 3, 8
    return None, 10, 3, 20


def brief(a: Any, detail: Detail) -> dict[str, Any]:
    """把 Answer 渲染成「看懂」包：主素材 + 热区 + 热评 + 缺失说明。"""
    chars, hot_top, samples, cm_items = _brief_caps(detail)
    payload: dict[str, Any] = {
        "primary": a.primary,
        "steps": _steps_text(a.steps),
        "video": video(a.video, Detail.BRIEF if detail is Detail.BRIEF else detail),
    }

    if a.primary == "subtitle" and a.subtitle:
        text, used = _subtitle_text(a.subtitle, chars)
        total = sum(len(seg.text) for seg in a.subtitle.segments)
        payload["points"] = {
            "lang": a.subtitle.lang,
            "text": text,
            "shown_chars": used,
            "total_chars": total,
            "truncated": used < total,
        }
    elif a.primary == "ai" and a.ai:
        payload["ai"] = {"summary": a.ai.summary, "outline": a.ai.outline[:5]}

    if a.danmaku:
        hot = danmaku_buckets(a.danmaku, bucket=30, top=hot_top, samples=samples)
        hot.pop("notice", None)
        payload["hot"] = {"total": hot["total"], "hot": hot["hot"]}

    if a.comments and a.comments.items:
        cm = comments(a.comments, detail, max_items=cm_items)
        cm.pop("notice", None)
        payload["comments"] = {
            "total": cm["total"],
            "has_more": cm["has_more"],
            "items": cm["items"],
        }

    if a.missing:
        payload["missing"] = a.missing
    return payload


def debrief(a: Any, detail: Detail) -> dict[str, Any]:
    """只看反应：热区 + 评论，附缺失说明。"""
    if detail is Detail.BRIEF:
        hot_top, samples, cm_items = 2, 1, 2
    elif detail is Detail.STANDARD:
        hot_top, samples, cm_items = 8, 3, 10
    else:
        hot_top, samples, cm_items = 10, 3, 20

    caps = (
        (4, 4, 2) if detail is Detail.BRIEF
        else (10, 10, 5) if detail is Detail.STANDARD
        else (20, 20, 10)
    )
    payload: dict[str, Any] = {
        "primary": a.primary,
        "video": video(a.video, Detail.BRIEF if detail is Detail.BRIEF else detail),
        "steps": _steps_text(a.steps),
    }
    if a.terms:
        items = a.terms[: caps[0]]
        payload["terms"] = (
            [{"term": t.get("term"), "count": t.get("count", 0)} for t in items]
            if detail is Detail.BRIEF
            else [{"term": t.get("term"), "count": t.get("count", 0),
                   "first_t": t.get("first_t"),
                   "sample": (t.get("samples") or [None])[0]} for t in items]
        )
    if a.keywords:
        items = a.keywords[: caps[1]]
        payload["keywords"] = (
            [{"term": k.get("term"), "count": k.get("count", 0)} for k in items]
            if detail is Detail.BRIEF
            else [{"term": k.get("term"), "count": k.get("count", 0),
                   "like": k.get("like", 0), "example": k.get("example")} for k in items]
        )
    if a.controversy:
        payload["controversy"] = a.controversy[: caps[2]]
    if a.danmaku:
        hot = danmaku_buckets(a.danmaku, bucket=30, top=hot_top, samples=samples)
        hot.pop("notice", None)
        payload["hot"] = hot
    if a.comments and a.comments.items:
        cm = comments(a.comments, detail, max_items=cm_items)
        cm.pop("notice", None)
        payload["comments"] = cm
    if a.missing:
        payload["missing"] = a.missing
    return payload


# ---------- 写操作的预览 / 结果 ----------


def write(result: Any) -> dict[str, Any]:
    """WriteResult → 对模型友好的结构；preview 不写库、result 带 op_id。

    uncertain 不只是一个状态码：带上 message 与回读证据，并指路 op_status，
    避免调用方在「写可能已生效」的情况下盲目重试。
    """
    payload: dict[str, Any] = {"action": result.action, "status": result.status}
    if result.op_id:
        payload["op_id"] = result.op_id
    if result.approval_id:
        payload["approval_id"] = result.approval_id
    if getattr(result, "idem_key", None):
        payload["idem_key"] = result.idem_key
    if result.preview is not None:
        payload["plan"] = result.preview
    if result.data is not None:
        payload["data"] = result.data
    if result.status == "preview":
        payload["next"] = result.preview.get("next") if result.preview else "确认后带 confirm=true"
    elif result.status == "pending_approval":
        payload["next"] = f"等待审批：bili approve {result.approval_id}"
    elif result.status == "uncertain":
        if getattr(result, "message", None):
            payload["message"] = result.message
        verification = (getattr(result, "extra", None) or {}).get("verification")
        if verification is not None:
            payload["verification"] = verification
        payload["next"] = (
            "写请求可能已生效：先用 idem_key 调 op_status 查回读结果，"
            "必要时稍后 reconcile"
        )
    return payload


# ---------- 私信 ----------


def dm_sessions(items: list[Any], max_items: int) -> dict[str, Any]:
    return {
        "sessions": [
            {"talker_uid": x.talker_uid,
             "last_text": x.last_text if len(x.last_text) <= 120 else x.last_text[:119] + "…",
             "ts": x.ts, "unread": x.unread, "session_type": x.session_type}
            for x in items[: max(max_items, 0)]
        ],
        "count": len(items),
    }


def dm_messages(uid: str, items: list[Any], max_items: int) -> dict[str, Any]:
    picked = items[-max(max_items, 1):] if max_items > 0 else []
    return {
        "uid": uid,
        "messages": [
            {"sender_uid": m.sender_uid,
             "text": m.text if len(m.text) <= 400 else m.text[:399] + "…",
             "ts": m.ts, "msg_key": m.msg_key}
            for m in picked
        ],
        "count": len(items),
    }
