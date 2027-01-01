"""bili-cli 命令行入口：info / doctor / tool / approvals / audit / maintenance 等。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
import time
from datetime import date, timedelta
from pathlib import Path

from . import runtime
from .endpoints import video
from .kernel import config as config_mod
from .kernel import logging as log_mod
from .kernel.errors import BiliError
from .store import db
from .store import maintenance
from .store import watch as watch_mod


def _emit(payload: dict, code: int = 0) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return code


async def _cmd_info(args) -> int:
    rt = runtime.get()
    started = time.perf_counter()
    try:
        v = await video.info(args.bvid, page=args.page)
    except BiliError as exc:
        rt.record_call(
            tool="cli.info", kind="browse", bvid=args.bvid, page=args.page, ok=False,
            ms=int((time.perf_counter() - started) * 1000),
        )
        return _emit(exc.to_dict(), 1)
    rt.record_call(
        tool="cli.info", kind="browse", bvid=v.bvid, cid=v.cid, page=v.page, ok=True,
        ms=int((time.perf_counter() - started) * 1000),
    )
    return _emit({"ok": True, "data": v.to_dict()})


def _cmd_doctor(args) -> int:
    rt = runtime.get()
    return _emit(
        {
            "ok": True,
            "config": str(config_mod.config_path()),
            "db": str(config_mod.db_path()),
            "schema": db.schema_version(rt.conn),
            "transport": rt.transport.stats(),
            "audit": rt.audit.counts(),
            "watch_days": len(watch_mod.history(rt.conn, limit=1000)),
        }
    )


def _cmd_tool(args) -> int:
    """按工具名直接调 dispatcher（handler/渲染/信封与其它入口共用）。"""
    from .dispatch import call_tool

    try:
        payload = json.loads(args.args or "{}")
    except json.JSONDecodeError as exc:
        return _emit({"ok": False, "code": "invalid_input", "message": f"--args 不是 JSON：{exc}"}, 2)
    if not isinstance(payload, dict):
        return _emit({"ok": False, "code": "invalid_input", "message": "--args 必须是 JSON 对象"}, 2)
    result = asyncio.run(call_tool(args.name, payload))
    print(result.text)
    return 1 if result.is_error else 0


def _cmd_approve(args) -> int:
    from .store import approvals
    from .usecases.writes import WriteService

    rt = runtime.get()
    item = approvals.get(rt.conn, args.approval_id)
    if not item or item["status"] != "pending":
        return _emit({"ok": False, "code": "not_found", "message": "没有待审批的该 id"}, 1)
    now_ms = int(time.time() * 1000)
    if item.get("expires_at") and item["expires_at"] < now_ms:
        approvals.expire(rt.conn, now_ms=now_ms)
        return _emit({"ok": False, "code": "approval_expired",
                      "message": "该审批已过期，请重新发起"}, 1)
    decided = approvals.decide(
        rt.conn, args.approval_id, status="approved",
        now_ms=int(time.time() * 1000), by="cli",
    )
    if not decided:
        return _emit({"ok": False, "code": "invalid_state",
                      "message": "该审批已被处理或已过期"}, 1)
    payload = item["payload"]
    action, kw = payload["action"], payload["args"]
    svc = WriteService()

    async def run() -> dict:
        if action == "comment_add":
            r = await svc.comment_add(kw["bvid"], kw["text"], root=kw.get("root"),
                                      parent=kw.get("parent"), confirm=True,
                                      force=True, reason=kw.get("reason"))
        elif action == "like":
            r = await svc.like(kw["bvid"], on=kw.get("on", True), confirm=True,
                               force=True, reason=kw.get("reason"))
        elif action == "follow":
            r = await svc.follow(kw["uid"], on=kw.get("on", True), confirm=True,
                                 force=True, reason=kw.get("reason"))
        elif action == "coin":
            r = await svc.coin(kw["bvid"], num=kw.get("num", 1), like=kw.get("like", False),
                               confirm=True, force=True, reason=kw.get("reason"))
        elif action == "triple":
            r = await svc.triple(kw["bvid"], confirm=True, force=True,
                                 reason=kw.get("reason"))
        elif action == "comment_delete":
            r = await svc.comment_delete(kw["bvid"], kw["rpid"], confirm=True,
                                         force=True, reason=kw.get("reason"))
        elif action == "dynamic_delete":
            r = await svc.dynamic_delete(kw["dyn_id"], confirm=True, force=True,
                                         reason=kw.get("reason"))
        elif action == "favorite":
            r = await svc.favorite(kw["bvid"], media_id=kw.get("media_id"),
                                   confirm=True, force=True, reason=kw.get("reason"))
        elif action == "favorite_remove":
            r = await svc.favorite_remove(kw["bvid"], media_id=kw.get("media_id"),
                                          confirm=True, force=True, reason=kw.get("reason"))
        elif action == "favorite_folder_create":
            r = await svc.favorite_folder_create(
                kw["title"], intro=kw.get("intro", ""), private=kw.get("private", False),
                confirm=True, force=True, reason=kw.get("reason"))
        elif action == "favorite_folder_delete":
            r = await svc.favorite_folder_delete(kw["media_id"], confirm=True,
                                                 force=True, reason=kw.get("reason"))
        elif action == "favorite_move":
            r = await svc.favorite_move(
                kw["bvid"], kw["to_media_id"], from_media_id=kw.get("from_media_id"),
                confirm=True, force=True, reason=kw.get("reason"))
        elif action == "dm_send":
            r = await svc.dm_send(kw["uid"], kw["text"], confirm=True, force=True,
                                  reason=kw.get("reason"))
        else:
            raise ValueError(f"未知审批动作：{action}")
        return {
            "action": r.action, "status": r.status, "op_id": r.op_id,
            "approval_id": r.approval_id, "data": r.data,
        }

    try:
        result = asyncio.run(run())
    except BiliError as exc:
        approvals.fail(rt.conn, args.approval_id, now_ms=int(time.time() * 1000))
        return _emit(exc.to_dict(), 1)
    except Exception as exc:  # Ctrl-C / 未预期异常也要留下可查状态
        from .kernel import errors as err_mod

        approvals.fail(rt.conn, args.approval_id, now_ms=int(time.time() * 1000))
        return _emit(err_mod.from_exception(exc).to_dict(), 1)
    return _emit({"ok": True, **result})


def _cmd_reject(args) -> int:
    from .store import approvals

    rt = runtime.get()
    item = approvals.decide(
        rt.conn, args.approval_id, status="rejected",
        now_ms=int(time.time() * 1000), by="cli",
    )
    if not item:
        return _emit({"ok": False, "code": "not_found", "message": "没有待审批的该 id"}, 1)
    return _emit({"ok": True, "approval_id": args.approval_id, "status": "rejected"})


def _cmd_op(args) -> int:
    rt = runtime.get()
    row = rt.audit.find_by_idem(args.idem_key)
    if not row:
        return _emit({"ok": True, "found": False, "idem_key": args.idem_key})
    return _emit({"ok": True, "found": True, **row})


def _cmd_approvals(args) -> int:
    from .store import approvals

    rt = runtime.get()
    if args.approvals_cmd == "expire":
        n = approvals.expire(rt.conn, now_ms=int(time.time() * 1000))
        return _emit({"ok": True, "expired": n})
    items = approvals.list_all(rt.conn, status=args.status, limit=args.limit)
    return _emit({"ok": True, "count": len(items), "items": items})


def _cmd_maintenance_dry(minutes: int) -> int:
    """dry-run 专用：只读连接 + 不做 schema 初始化，保证零写。

    库不存在时明确报 not_found，而不是静默建一个空库再报 0/0。
    """
    db_file = config_mod.db_path()  # 默认即 data_dir()/"state.db"，并尊重 BILI_CLI_DB 覆盖
    if not db_file.exists():
        return _emit({"ok": False, "code": "not_found", "message": "state.db 不存在"}, 1)
    try:
        uri = f"{db_file.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            result = maintenance.preview(
                conn, now_ms=int(time.time() * 1000), minutes=minutes
            )
        finally:
            conn.close()
    except (OverflowError, ValueError) as exc:
        return _emit({"ok": False, "code": "invalid_input", "message": str(exc)}, 2)
    except sqlite3.Error as exc:
        return _emit({"ok": False, "code": "internal_error",
                      "message": f"读取 state.db 失败：{exc}"}, 1)
    return _emit({"ok": True, **result})


def _cmd_maintenance(args) -> int:
    """一次跑完过期审批 + 超时 pending 审计（cron / 任务计划入口）。"""
    try:
        maintenance.validate_minutes(args.minutes)
    except ValueError as exc:
        return _emit({"ok": False, "code": "invalid_input", "message": str(exc)}, 2)

    if args.dry_run:
        return _cmd_maintenance_dry(args.minutes)

    try:
        rt = runtime.get()
        result = maintenance.run(
            rt.conn,
            rt.audit,
            now_ms=int(time.time() * 1000),
            minutes=args.minutes,
            dry_run=False,
        )
    except ValueError as exc:
        return _emit({"ok": False, "code": "invalid_input", "message": str(exc)}, 2)
    except OverflowError as exc:
        return _emit({"ok": False, "code": "invalid_input",
                      "message": f"minutes 过大：{exc}"}, 2)
    except sqlite3.Error as exc:
        return _emit({"ok": False, "code": "internal_error",
                      "message": f"维护失败：{exc}"}, 1)
    return _emit({"ok": True, **result})


def _cmd_audit(args) -> int:
    rt = runtime.get()
    if args.audit_cmd == "list":
        rows = rt.audit.query(status=args.status, limit=args.limit)
        return _emit({"ok": True, "count": len(rows), "items": rows})
    if args.audit_cmd == "export":
        rows = rt.audit.query(limit=100000)
        out = Path(args.out) if args.out else config_mod.data_dir() / "audit-export.jsonl"
        with out.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return _emit({"ok": True, "path": str(out), "count": len(rows)})
    if args.audit_cmd == "reconcile":
        return _emit(asyncio.run(_reconcile(rt)))
    if args.audit_cmd == "sweep":
        if args.minutes < 1:
            return _emit({"ok": False, "code": "invalid_input",
                          "message": "--minutes 至少为 1"}, 2)
        cutoff = int(time.time() * 1000) - args.minutes * 60 * 1000
        n = rt.audit.sweep_pending(older_than_ms=cutoff, now_ms=int(time.time() * 1000))
        return _emit({"ok": True, "swept": n, "minutes": args.minutes})
    return _emit({"ok": False, "code": "invalid_input", "message": "未知子命令"}, 2)


async def _reconcile(rt) -> dict:
    """只对 comment.create/reply 的 uncertain 记录做回读；其它动作留给人工。"""
    from .endpoints import _sdk, video

    pending = rt.audit.query(status="uncertain", limit=200)
    fixed = failed = skipped = 0
    for row in pending:
        if not str(row.get("action", "")).startswith("comment."):
            skipped += 1
            continue
        text = (row.get("my_text") or "").strip()
        if not text:
            skipped += 1
            continue
        try:
            bvid = _sdk.to_bvid(row["target_id"])
            found = None
            for page in (1, 2, 3, 4, 5):
                page_obj = await video.comments(bvid, page=page, sort="time")
                for item in page_obj.items:
                    if item.text.strip() == text:
                        found = item
                        break
                if found or not page_obj.has_more:
                    break
        except BiliError:
            skipped += 1
            continue
        if found:
            rt.audit.backfill(row["op_id"], status="confirmed",
                              returned_ids={"rpid": found.rpid}, message="reconcile: 回读命中")
            fixed += 1
        else:
            rt.audit.backfill(row["op_id"], status="failed", message="reconcile: 回读未找到")
            failed += 1
    return {"ok": True, "confirmed": fixed, "failed": failed, "skipped": skipped, "total": len(pending)}


def _cmd_rollup(args) -> int:
    rt = runtime.get()
    day = args.day or (date.today() - timedelta(days=1)).isoformat()
    videos = watch_mod.rollup_watch(rt.conn, day)
    return _emit({"ok": True, "day": day, "videos": videos})


def _cmd_prune(args) -> int:
    rt = runtime.get()
    days = args.days if args.days is not None else rt.config.audit.call_log_days
    before = int(time.time() * 1000) - days * 86400 * 1000
    removed = watch_mod.prune_calls(rt.conn, before_ms=before)
    return _emit({"ok": True, "kept_days": days, "removed": removed})


def main(argv: list[str] | None = None) -> int:
    log_mod.setup("WARNING")
    parser = argparse.ArgumentParser(prog="bili", description="bili-cli 命令行工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_info = sub.add_parser("info", help="视频元信息")
    p_info.add_argument("bvid")
    p_info.add_argument("--page", type=int, default=1)
    p_info.set_defaults(func=lambda a: asyncio.run(_cmd_info(a)))

    p_doc = sub.add_parser("doctor", help="配置、数据库、审计计数")
    p_doc.set_defaults(func=_cmd_doctor)

    p_tool = sub.add_parser("tool", help="按工具名调用（JSON 参数）")
    p_tool.add_argument("name")
    p_tool.add_argument("--args", default="{}", help="JSON 参数对象")
    p_tool.set_defaults(func=_cmd_tool)

    p_op = sub.add_parser("op", help="按幂等键查一条写操作的审计状态")
    p_op.add_argument("idem_key")
    p_op.set_defaults(func=_cmd_op)

    p_appr = sub.add_parser("approvals", help="审批队列：list / expire")
    appr_sub = p_appr.add_subparsers(dest="approvals_cmd", required=True)
    a_list2 = appr_sub.add_parser("list")
    a_list2.add_argument("--status", choices=["pending", "approved", "rejected", "expired"])
    a_list2.add_argument("--limit", type=int, default=50)
    appr_sub.add_parser("expire")
    p_appr.set_defaults(func=_cmd_approvals)

    p_ok = sub.add_parser("approve", help="批准一条待审批的写操作并执行")
    p_ok.add_argument("approval_id")
    p_ok.set_defaults(func=_cmd_approve)

    p_no = sub.add_parser("reject", help="拒绝一条待审批的写操作")
    p_no.add_argument("approval_id")
    p_no.set_defaults(func=_cmd_reject)

    p_audit = sub.add_parser("audit", help="审计台账：list / export / reconcile")
    audit_sub = p_audit.add_subparsers(dest="audit_cmd", required=True)
    a_list = audit_sub.add_parser("list")
    a_list.add_argument("--status", choices=["pending", "confirmed", "failed", "uncertain"])
    a_list.add_argument("--limit", type=int, default=50)
    a_export = audit_sub.add_parser("export")
    a_export.add_argument("--out")
    a_sweep = audit_sub.add_parser("sweep")
    a_sweep.add_argument("--minutes", type=int, default=30, help="超过多少分钟的 pending 记 uncertain")
    audit_sub.add_parser("reconcile")
    p_audit.set_defaults(func=_cmd_audit)

    p_roll = sub.add_parser("rollup", help="把某天的浏览调用聚合进 watch_daily")
    p_roll.add_argument("--day", help="YYYY-MM-DD，默认昨天")
    p_roll.set_defaults(func=_cmd_rollup)

    p_prune = sub.add_parser("prune", help="清理过期的读调用日志")
    p_prune.add_argument("--days", type=int, help="保留天数，默认取 audit.call_log_days")
    p_prune.set_defaults(func=_cmd_prune)

    p_maint = sub.add_parser("maintenance", help="过期审批 + 超时 pending 审计一次清扫")
    p_maint.add_argument(
        "--minutes",
        type=int,
        default=maintenance.DEFAULT_MINUTES,
        help=f"审计 pending 超时分钟数，默认 {maintenance.DEFAULT_MINUTES}，"
             f"范围 1..{maintenance.MAX_MINUTES}",
    )
    p_maint.add_argument("--dry-run", action="store_true", help="只统计不写库")
    p_maint.set_defaults(func=_cmd_maintenance)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
