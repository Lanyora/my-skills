"""写操作的编排：预览 → 审计 intent → L2 写 → 审计 result。

L2（endpoints/act.py）只管发请求；审计、幂等、审批都在这里。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..endpoints import act as act_api
from ..endpoints import dm as dm_api
from ..endpoints import favorite as favorite_api
from ..endpoints import user as user_api
from ..endpoints import video as video_api
from ..endpoints.models import CommentPage
from ..kernel.clock import Clock
from ..kernel.errors import BiliError, invalid_input, not_logged_in
from ..kernel.ids import is_bvid, to_id
from ..store import approvals
from ..store.audit import AuditLedger, OpContext
from ..transport import Transport
from ..transport.creds import CredentialStore


@dataclass
class WriteResult:
    action: str
    status: str                     # preview | pending_approval | confirmed | failed | uncertain
    op_id: str | None = None
    approval_id: str | None = None
    data: dict[str, Any] | None = None
    preview: dict[str, Any] | None = None
    idem_key: str | None = None
    message: str | None = None      # status=uncertain 时的说明（回读不一致/失败、回执不完整）
    extra: dict[str, Any] = field(default_factory=dict)


# 回读核验：动作自己给出「期望 / 实际 / 是否一致」，这里只管汇总与定性。
VerifyFn = Callable[[], Awaitable[dict[str, dict[str, Any]]]]


def _account_mid() -> str:
    cred = CredentialStore().load()
    if not cred or not cred.dedeuserid:
        raise not_logged_in(next="写操作需要登录：先放好 credential.json")
    return to_id(cred.dedeuserid)


def _idem(action: str, target: str, account: str, payload: dict[str, Any], bucket: int = 0) -> str:
    raw = "|".join(
        [action, target, account, str(bucket),
         json.dumps(payload, sort_keys=True, ensure_ascii=False)]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _digest(raw: Any) -> str:
    return hashlib.sha256(json.dumps(raw, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:32]


class WriteService:
    def __init__(
        self,
        *,
        transport: Transport | None = None,
        conn: sqlite3.Connection | None = None,
        clock: Clock | None = None,
        cfg: Any | None = None,
    ) -> None:
        from .. import runtime

        rt = runtime.get()
        self.transport = transport or rt.transport
        self.conn = conn or rt.conn
        self.clock = clock or rt.clock
        self.config = cfg or rt.config
        self.ledger = AuditLedger(self.conn, self.clock)

    def _now_ms(self) -> int:
        return int(self.clock.now() * 1000)

    def _apply_mode(
        self, key: str, confirm: bool, defer: bool, force: bool = False
    ) -> tuple[bool, bool]:
        """write.mode / allowed_actions 真正生效；force 供 approve --force 执行已审批的操作。"""
        cfg = self.config.write
        if force:
            # approve 只跳过 preview/queue；off 与白名单仍然生效
            if cfg.allowed_actions and key not in tuple(cfg.allowed_actions):
                raise BiliError("permission_denied", f"{key} 不在 write.allowed_actions 白名单里")
            if cfg.mode == "off":
                raise BiliError("permission_denied", "写操作已关闭（write.mode=off）")
            return True, False
        if cfg.allowed_actions and key not in tuple(cfg.allowed_actions):
            raise BiliError("permission_denied", f"{key} 不在 write.allowed_actions 白名单里")
        if cfg.mode == "off":
            raise BiliError("permission_denied", "写操作已关闭（write.mode=off）")
        if cfg.mode == "preview":
            return False, False
        if cfg.mode == "queue":
            return confirm, True
        return confirm, defer

    async def _video_title(self, bvid: str) -> str:
        try:
            return (await video_api.info(bvid, transport=self.transport)).title
        except BiliError:
            return ""

    async def _user_name(self, uid: str) -> str:
        try:
            return (await user_api.profile(uid, transport=self.transport)).name
        except (BiliError, KeyError):
            return ""

    async def _run(
        self,
        *,
        action: str,
        target_kind: str,
        target_id: str,
        idem: str,
        ctx: OpContext,
        call: Callable[[], Awaitable[dict]],
        extract: Callable[[dict], tuple[bool, dict[str, Any]]],
        extra: dict[str, Any] | None = None,
        uncertain_message: str | None = None,
        verify: VerifyFn | None = None,
        cid: str | None = None,
        root_id: str | None = None,
        parent_id: str | None = None,
        request: dict[str, Any] | None = None,
    ) -> WriteResult:
        op_id = self.ledger.intent(
            action=action,
            target_kind=target_kind,
            target_id=target_id,
            account_mid=_account_mid(),
            idem_key=idem,
            cid=cid,
            root_id=root_id,
            parent_id=parent_id,
            request=request,
            ctx=ctx,
        )
        try:
            raw = await call()
        except BiliError as exc:
            # 只有「发出去但没拿到明确回执」才算 uncertain（超时/网络中断）；
            # 预检拒绝、风控码、5xx 都是上游明确拒绝，记 failed。
            sent = getattr(exc, "sent", True)
            cause = exc.detail.get("cause")
            status = "uncertain" if sent and cause in ("timeout", "network") else "failed"
            self.ledger.result(op_id, status=status, message=exc.message)
            # 让上层错误信封也能拿到对账线索
            exc.detail.setdefault("op_id", op_id)
            exc.detail.setdefault("idem_key", idem)
            raise
        # SDK 的 delete/like 在 data 为空时返回 None，视作成功（异常已由 SDK 抛过）
        ok, returned = extract(raw or {})
        status = "confirmed" if ok else "uncertain"
        message = None if ok else uncertain_message
        upstream_code = returned.get("code")
        if not ok and upstream_code not in (None, 0):
            # 上游明确返回非 0 code：确定没成功，不是「结果不明」
            status = "failed"
            message = f"上游返回 code={upstream_code}"
        returned_ids: dict[str, Any] = dict(returned.get("ids") or {})
        result_extra: dict[str, Any] = dict(extra or {})
        # 回读必须落在写请求之后、审计 result 之前：写已经发出去了，
        # 回读只决定「confirmed 还是 uncertain」，不能反过来推翻写结果。
        if ok and verify is not None and self.config.write.verify_after_write:
            verified, verify_message, verification = await self._readback(verify)
            # 动作 ID 与核验信息分开放：returned_ids 仍是 ID，核验收敛到 verification
            returned_ids["verification"] = verification
            result_extra["verification"] = verification
            if verified is not True:
                status = "uncertain"
                message = verify_message
        self.ledger.result(
            op_id,
            status=status,
            code=returned.get("code"),
            message=message,
            returned_ids=returned_ids,
            digest=_digest(raw),
        )
        return WriteResult(
            action=action,
            status=status,
            op_id=op_id,
            data=raw,
            idem_key=idem,
            message=message,
            extra=result_extra,
        )

    # ---------- 动作 ----------

    async def like(
        self,
        bvid: str,
        *,
        on: bool = True,
        confirm: bool = False,
        defer: bool = False,
        force: bool = False,
        reason: str | None = None,
    ) -> WriteResult:
        bvid = _check_bvid(bvid)
        key = "like" if on else "unlike"
        confirm, defer = self._apply_mode(key, confirm, defer, force)
        account = _account_mid()
        action = key
        title = await self._video_title(bvid)
        window = max(self.config.write.idempotency_window_s, 1)
        idem = _idem(action, bvid, account, {}, int(self.clock.now() // window))
        preview = {
            "dry_run": True,
            "action": action,
            "target": {"bvid": bvid, "title": title},
            "idem_key": idem,
            "next": "确认后带 confirm=true 重新调用",
        }
        if defer:
            return WriteResult(
                action=action, status="pending_approval",
                approval_id=self._enqueue("like", {"bvid": bvid, "on": on, "reason": reason}),
                preview=preview,
            )
        if not confirm:
            return WriteResult(action=action, status="preview", preview=preview, idem_key=idem)

        def extract(raw: dict) -> tuple[bool, dict[str, Any]]:
            return raw.get("code", 0) == 0, {"code": raw.get("code")}

        async def verify() -> dict[str, dict[str, Any]]:
            liked = await video_api.has_liked(bvid, transport=self.transport)
            return {"liked": {"expected": on, "actual": liked, "ok": bool(liked) == on}}

        return await self._run(
            action=action, target_kind="video", target_id=bvid, idem=idem,
            ctx=OpContext(video_title=title),
            call=lambda: act_api.like(bvid, on=on, transport=self.transport),
            extract=extract, verify=verify,
        )

    async def follow(
        self,
        uid: str,
        *,
        on: bool = True,
        confirm: bool = False,
        defer: bool = False,
        force: bool = False,
        reason: str | None = None,
    ) -> WriteResult:
        uid = to_id(uid)
        if not uid.isdigit() or int(uid) <= 0:
            raise invalid_input(f"不是合法的 UID：{uid!r}", next="传数字 UID")
        key = "follow" if on else "unfollow"
        confirm, defer = self._apply_mode(key, confirm, defer, force)
        account = _account_mid()
        name = await self._user_name(uid)
        window = max(self.config.write.idempotency_window_s, 1)
        idem = _idem(key, uid, account, {}, int(self.clock.now() // window))
        preview = {
            "dry_run": True, "action": key,
            "target": {"uid": uid, "name": name},
            "idem_key": idem, "next": "确认后带 confirm=true 重新调用",
        }
        if defer:
            return WriteResult(
                action=key, status="pending_approval",
                approval_id=self._enqueue("follow", {"uid": uid, "on": on, "reason": reason}),
                preview=preview, idem_key=idem,
            )
        if not confirm:
            return WriteResult(action=key, status="preview", preview=preview, idem_key=idem)

        def extract(raw: dict) -> tuple[bool, dict[str, Any]]:
            return raw.get("code", 0) == 0, {"code": raw.get("code")}

        async def verify() -> dict[str, dict[str, Any]]:
            attribute = await user_api.relation(uid, transport=self.transport)
            following = bool(attribute & 2)  # 关系位：attribute & 2 == 已关注
            return {"following": {
                "expected": on, "actual": following, "ok": following == on,
                "detail": {"relation_attribute": attribute},
            }}

        return await self._run(
            action=key, target_kind="user", target_id=uid, idem=idem,
            ctx=OpContext(target_name=name), request={"reason": reason},
            call=lambda: act_api.follow(uid, on=on, transport=self.transport),
            extract=extract, verify=verify,
        )

    async def coin(
        self,
        bvid: str,
        *,
        num: int = 1,
        like: bool = False,
        confirm: bool = False,
        defer: bool = False,
        force: bool = False,
        reason: str | None = None,
    ) -> WriteResult:
        bvid = _check_bvid(bvid)
        if num not in (1, 2):
            raise invalid_input(f"投币数只能是 1 或 2，收到 {num}")
        confirm, defer = self._apply_mode("coin", confirm, defer, force)
        account = _account_mid()
        info = await video_api.info(bvid, transport=self.transport)
        window = max(self.config.write.idempotency_window_s, 1)
        idem = _idem("coin", info.aid, account, {"num": num, "like": like},
                     int(self.clock.now() // window))
        preview = {
            "dry_run": True, "action": "coin",
            "target": {"bvid": bvid, "title": info.title},
            "content": f"{num} 枚硬币" + ("，顺带点赞" if like else ""),
            "idem_key": idem, "next": "确认后带 confirm=true 重新调用",
        }
        if defer:
            return WriteResult(
                action="coin", status="pending_approval",
                approval_id=self._enqueue("coin", {"bvid": bvid, "num": num, "like": like,
                                                   "reason": reason}),
                preview=preview, idem_key=idem,
            )
        if not confirm:
            return WriteResult(action="coin", status="preview", preview=preview, idem_key=idem)

        def extract(raw: dict) -> tuple[bool, dict[str, Any]]:
            return raw.get("code", 0) == 0, {"code": raw.get("code")}

        async def verify() -> dict[str, dict[str, Any]]:
            coins = await video_api.pay_coins(bvid, transport=self.transport)
            return {"pay_coins": {
                "expected": f">= {num}", "actual": coins, "ok": coins >= num,
            }}

        return await self._run(
            action="coin", target_kind="video", target_id=info.aid, idem=idem,
            ctx=OpContext(video_title=info.title),
            cid=info.cid, request={"num": num, "like": like, "reason": reason},
            call=lambda: act_api.coin(bvid, num=num, like=like, transport=self.transport),
            extract=extract, verify=verify,
        )

    async def triple(
        self,
        bvid: str,
        *,
        confirm: bool = False,
        defer: bool = False,
        force: bool = False,
        reason: str | None = None,
    ) -> WriteResult:
        bvid = _check_bvid(bvid)
        confirm, defer = self._apply_mode("triple", confirm, defer, force)
        account = _account_mid()
        info = await video_api.info(bvid, transport=self.transport)
        window = max(self.config.write.idempotency_window_s, 1)
        idem = _idem("triple", info.aid, account, {}, int(self.clock.now() // window))
        preview = {
            "dry_run": True, "action": "triple",
            "target": {"bvid": bvid, "title": info.title},
            "content": "一键三连（点赞 + 投币 + 收藏）",
            "idem_key": idem, "next": "确认后带 confirm=true 重新调用",
        }
        if defer:
            return WriteResult(
                action="triple", status="pending_approval",
                approval_id=self._enqueue("triple", {"bvid": bvid, "reason": reason}),
                preview=preview, idem_key=idem,
            )
        if not confirm:
            return WriteResult(action="triple", status="preview", preview=preview, idem_key=idem)

        def extract(raw: dict) -> tuple[bool, dict[str, Any]]:
            return raw.get("code", 0) == 0, {"code": raw.get("code")}

        async def verify() -> dict[str, dict[str, Any]]:
            liked = await video_api.has_liked(bvid, transport=self.transport)
            favoured = await video_api.has_favoured(bvid, transport=self.transport)
            coins = await video_api.pay_coins(bvid, transport=self.transport)
            return {
                "liked": {"expected": True, "actual": liked, "ok": bool(liked)},
                "favoured": {"expected": True, "actual": favoured, "ok": bool(favoured)},
                "pay_coins": {"expected": ">= 1", "actual": coins, "ok": coins >= 1},
            }

        return await self._run(
            action="triple", target_kind="video", target_id=info.aid, idem=idem,
            ctx=OpContext(video_title=info.title),
            cid=info.cid, request={"reason": reason},
            call=lambda: act_api.triple(bvid, transport=self.transport),
            extract=extract, verify=verify,
        )

    async def favorite(
        self,
        bvid: str,
        *,
        media_id: str | None = None,
        confirm: bool = False,
        defer: bool = False,
        force: bool = False,
        reason: str | None = None,
    ) -> WriteResult:
        bvid = _check_bvid(bvid)
        confirm, defer = self._apply_mode("favorite", confirm, defer, force)
        account = _account_mid()
        title = await self._video_title(bvid)
        folders = await favorite_api.folders(account, bvid=bvid, transport=self.transport)
        if not folders:
            raise invalid_input("没有可用的收藏夹", next="先在网页端建一个收藏夹")
        if media_id is not None:
            media_id = str(media_id)
            if media_id not in {f.media_id for f in folders}:
                raise invalid_input(f"收藏夹 {media_id} 不在你的收藏夹列表里")
        target = next((f for f in folders if f.media_id == media_id), folders[0])
        media_id = target.media_id
        window = max(self.config.write.idempotency_window_s, 1)
        idem = _idem("favorite", bvid, account, {"media_id": media_id}, int(self.clock.now() // window))
        preview = {
            "dry_run": True,
            "action": "favorite",
            "target": {"bvid": bvid, "title": title,
                       "folder": {"media_id": media_id, "title": target.title}},
            "idem_key": idem,
            "next": "确认后带 confirm=true 重新调用",
        }
        if defer:
            return WriteResult(
                action="favorite", status="pending_approval",
                approval_id=self._enqueue("favorite", {"bvid": bvid, "media_id": media_id,
                                                       "reason": reason}),
                preview=preview,
            )
        if not confirm:
            return WriteResult(action="favorite", status="preview", preview=preview, idem_key=idem)

        def extract(raw: dict) -> tuple[bool, dict[str, Any]]:
            return raw.get("code", 0) == 0, {"code": raw.get("code")}

        async def verify() -> dict[str, dict[str, Any]]:
            favoured = await video_api.has_favoured(bvid, transport=self.transport)
            return {"favoured": {"expected": True, "actual": favoured, "ok": favoured is True}}

        result = await self._run(
            action="favorite", target_kind="video", target_id=bvid, idem=idem,
            ctx=OpContext(video_title=title),
            call=lambda: favorite_api.add(bvid, media_id, transport=self.transport),
            extract=extract, verify=verify,
        )
        self.transport.invalidate_prefix(f"favorite.folders:{account}:")
        return result

    async def favorite_remove(
        self,
        bvid: str,
        *,
        media_id: str | None = None,
        confirm: bool = False,
        defer: bool = False,
        force: bool = False,
        reason: str | None = None,
    ) -> WriteResult:
        bvid = _check_bvid(bvid)
        confirm, defer = self._apply_mode("favorite_remove", confirm, defer, force)
        account = _account_mid()
        title = await self._video_title(bvid)
        folders = await favorite_api.folders(account, bvid=bvid, transport=self.transport)
        if media_id is not None:
            targets = [f for f in folders if f.media_id == str(media_id)]
            if not targets:
                raise invalid_input(f"收藏夹 {media_id} 不在你的收藏夹列表里")
        else:
            targets = [f for f in folders if f.fav_state == 1]
        if not targets:
            raise invalid_input("该视频不在任何收藏夹", next="无需取消收藏")
        target = targets[0]
        window = max(self.config.write.idempotency_window_s, 1)
        idem = _idem("favorite_remove", bvid, account,
                     {"media_id": ",".join(f.media_id for f in targets)},
                     int(self.clock.now() // window))
        preview = {
            "dry_run": True,
            "action": "favorite_remove",
            "target": {"bvid": bvid, "title": title,
                       "folders": [{"media_id": f.media_id, "title": f.title} for f in targets]},
            "idem_key": idem,
            "next": "确认后带 confirm=true 重新调用",
        }
        if defer:
            return WriteResult(
                action="favorite_remove", status="pending_approval",
                approval_id=self._enqueue("favorite_remove",
                                          {"bvid": bvid, "media_id": target.media_id,
                                           "reason": reason}),
                preview=preview,
            )
        if not confirm:
            return WriteResult(action="favorite_remove", status="preview", preview=preview, idem_key=idem)

        async def do_remove() -> dict:
            raw: dict = {}
            for folder in targets:
                raw = await favorite_api.remove(bvid, folder.media_id, transport=self.transport)
            return raw

        def extract(raw: dict) -> tuple[bool, dict[str, Any]]:
            return raw.get("code", 0) == 0, {"code": raw.get("code")}

        async def verify() -> dict[str, dict[str, Any]]:
            favoured = await video_api.has_favoured(bvid, transport=self.transport)
            return {"favoured": {"expected": False, "actual": favoured, "ok": favoured is False}}

        result = await self._run(
            action="favorite_remove", target_kind="video", target_id=bvid, idem=idem,
            ctx=OpContext(video_title=title),
            call=do_remove, extract=extract, verify=verify,
        )
        self.transport.invalidate_prefix(f"favorite.folders:{account}:")
        return result

    async def favorite_folder_create(
        self,
        title: str,
        *,
        intro: str = "",
        private: bool = False,
        confirm: bool = False,
        defer: bool = False,
        force: bool = False,
        reason: str | None = None,
    ) -> WriteResult:
        title = title.strip()
        if not title or len(title) > 40:
            raise invalid_input("收藏夹名称需为 1–40 字")
        intro = intro.strip()
        if len(intro) > 200:
            raise invalid_input("收藏夹简介不能超过 200 字")
        confirm, defer = self._apply_mode("favorite_folder_create", confirm, defer, force)
        account = _account_mid()
        window = max(self.config.write.idempotency_window_s, 1)
        idem = _idem("favorite.folder.create", title, account,
                     {"intro": intro, "private": private}, int(self.clock.now() // window))
        preview = {
            "dry_run": True,
            "action": "favorite.folder.create",
            "target": {"title": title, "intro": intro, "private": private},
            "idem_key": idem,
            "next": "确认后带 confirm=true 重新调用",
        }
        if defer:
            return WriteResult(
                action="favorite.folder.create", status="pending_approval",
                approval_id=self._enqueue("favorite_folder_create",
                                          {"title": title, "intro": intro,
                                           "private": private, "reason": reason}),
                preview=preview,
            )
        if not confirm:
            return WriteResult(action="favorite.folder.create", status="preview",
                               preview=preview, idem_key=idem)

        def extract(raw: dict) -> tuple[bool, dict[str, Any]]:
            media_id = raw.get("id") or raw.get("media_id")
            if not media_id and isinstance(raw.get("data"), dict):
                media_id = raw["data"].get("id") or raw["data"].get("media_id")
            ok = raw.get("code", 0) == 0
            return ok, {"code": raw.get("code"),
                        "ids": {"media_id": to_id(media_id)} if media_id else {}}

        async def verify() -> dict[str, dict[str, Any]]:
            self.transport.invalidate_prefix(f"favorite.folders:{account}:")
            folders = await favorite_api.my_folders(transport=self.transport)
            hit = next((f for f in folders if f.title == title), None)
            return {"created": {"expected": True, "actual": bool(hit), "ok": hit is not None}}

        result = await self._run(
            action="favorite.folder.create", target_kind="folder", target_id=title, idem=idem,
            ctx=OpContext(target_name=title), call=lambda: favorite_api.create_folder(
                title, intro=intro, private=private, transport=self.transport),
            extract=extract, verify=verify,
        )
        self.transport.invalidate_prefix(f"favorite.folders:{account}:")
        return result

    async def favorite_folder_delete(
        self,
        media_id: str,
        *,
        confirm: bool = False,
        defer: bool = False,
        force: bool = False,
        reason: str | None = None,
    ) -> WriteResult:
        media_id = str(media_id).strip()
        if not media_id.isdigit():
            raise invalid_input(f"不是合法的收藏夹 id：{media_id!r}")
        confirm, defer = self._apply_mode("favorite_folder_delete", confirm, defer, force)
        account = _account_mid()
        folders = await favorite_api.my_folders(transport=self.transport)
        target = next((f for f in folders if f.media_id == media_id), None)
        if target is None:
            raise invalid_input(f"收藏夹 {media_id} 不在你的收藏夹列表里")
        window = max(self.config.write.idempotency_window_s, 1)
        idem = _idem("favorite.folder.delete", media_id, account, {}, int(self.clock.now() // window))
        preview = {
            "dry_run": True,
            "action": "favorite.folder.delete",
            "target": {"media_id": media_id, "title": target.title, "count": target.count},
            "idem_key": idem,
            "next": "确认后带 confirm=true 重新调用；收藏夹内视频会一并删除",
        }
        if defer:
            return WriteResult(
                action="favorite.folder.delete", status="pending_approval",
                approval_id=self._enqueue("favorite_folder_delete",
                                          {"media_id": media_id, "reason": reason}),
                preview=preview,
            )
        if not confirm:
            return WriteResult(action="favorite.folder.delete", status="preview",
                               preview=preview, idem_key=idem)

        def extract(raw: dict) -> tuple[bool, dict[str, Any]]:
            return raw.get("code", 0) == 0, {"code": raw.get("code")}

        async def verify() -> dict[str, dict[str, Any]]:
            self.transport.invalidate_prefix(f"favorite.folders:{account}:")
            folders = await favorite_api.my_folders(transport=self.transport)
            still = any(f.media_id == media_id for f in folders)
            return {"deleted": {"expected": True, "actual": not still, "ok": not still}}

        result = await self._run(
            action="favorite.folder.delete", target_kind="folder", target_id=media_id, idem=idem,
            ctx=OpContext(target_name=target.title),
            call=lambda: favorite_api.delete_folders([media_id], transport=self.transport),
            extract=extract, verify=verify,
        )
        self.transport.invalidate_prefix(f"favorite.folders:{account}:")
        return result

    async def favorite_move(
        self,
        bvid: str,
        to_media_id: str,
        *,
        from_media_id: str | None = None,
        confirm: bool = False,
        defer: bool = False,
        force: bool = False,
        reason: str | None = None,
    ) -> WriteResult:
        bvid = _check_bvid(bvid)
        to_media_id = str(to_media_id).strip()
        if not to_media_id.isdigit():
            raise invalid_input(f"不是合法的目标收藏夹 id：{to_media_id!r}")
        confirm, defer = self._apply_mode("favorite_move", confirm, defer, force)
        account = _account_mid()
        info = await video_api.info(bvid, transport=self.transport)
        folders = await favorite_api.my_folders(bvid=bvid, transport=self.transport)
        to_folder = next((f for f in folders if f.media_id == to_media_id), None)
        if to_folder is None:
            raise invalid_input(f"目标收藏夹 {to_media_id} 不在你的收藏夹列表里")
        if from_media_id is not None:
            from_media_id = str(from_media_id).strip()
            source = next((f for f in folders if f.media_id == from_media_id), None)
            if source is None:
                raise invalid_input(f"源收藏夹 {from_media_id} 不在你的收藏夹列表里")
            if source.fav_state != 1:
                raise invalid_input(f"该视频不在收藏夹 {from_media_id} 里", next="换一个源收藏夹")
        else:
            source = next((f for f in folders if f.fav_state == 1 and f.media_id != to_media_id), None)
            if source is None:
                raise invalid_input("该视频不在任何其他收藏夹", next="无需移动")
        if source.media_id == to_media_id:
            raise invalid_input("源收藏夹与目标收藏夹相同")
        window = max(self.config.write.idempotency_window_s, 1)
        idem = _idem("favorite.move", bvid, account,
                     {"from": source.media_id, "to": to_media_id}, int(self.clock.now() // window))
        preview = {
            "dry_run": True,
            "action": "favorite.move",
            "target": {"bvid": bvid, "title": info.title},
            "from": {"media_id": source.media_id, "title": source.title},
            "to": {"media_id": to_media_id, "title": to_folder.title},
            "idem_key": idem,
            "next": "确认后带 confirm=true 重新调用",
        }
        if defer:
            return WriteResult(
                action="favorite.move", status="pending_approval",
                approval_id=self._enqueue("favorite_move",
                                          {"bvid": bvid, "to_media_id": to_media_id,
                                           "from_media_id": source.media_id,
                                           "reason": reason}),
                preview=preview,
            )
        if not confirm:
            return WriteResult(action="favorite.move", status="preview", preview=preview, idem_key=idem)

        def extract(raw: dict) -> tuple[bool, dict[str, Any]]:
            return raw.get("code", 0) == 0, {"code": raw.get("code")}

        async def verify() -> dict[str, dict[str, Any]]:
            self.transport.invalidate_prefix(f"favorite.folders:{account}:")
            after = await favorite_api.my_folders(bvid=bvid, transport=self.transport)
            target = next((f for f in after if f.media_id == to_media_id), None)
            old = next((f for f in after if f.media_id == source.media_id), None)
            checks = {
                "moved_in": {"expected": True, "actual": bool(target and target.fav_state == 1),
                             "ok": bool(target and target.fav_state == 1)},
            }
            if source.media_id != to_media_id:
                checks["moved_out"] = {
                    "expected": True,
                    "actual": bool(old and old.fav_state == 0),
                    "ok": bool(old and old.fav_state == 0),
                }
            return checks

        result = await self._run(
            action="favorite.move", target_kind="video", target_id=bvid, idem=idem,
            cid=to_id(info.cid), request={"from": source.media_id, "to": to_media_id},
            ctx=OpContext(video_title=info.title),
            call=lambda: favorite_api.move(to_id(info.aid), source.media_id, to_media_id,
                                           transport=self.transport),
            extract=extract, verify=verify,
        )
        self.transport.invalidate_prefix(f"favorite.folders:{account}:")
        return result

    async def dm_send(
        self,
        uid: str,
        text: str,
        *,
        confirm: bool = False,
        defer: bool = False,
        force: bool = False,
        reason: str | None = None,
    ) -> WriteResult:
        uid = str(uid).strip()
        if not uid.isdigit() or int(uid) <= 0:
            raise invalid_input(f"不是合法的 UID：{uid}")
        text = text.strip()
        if not text:
            raise invalid_input("私信内容不能为空")
        if len(text) > 1000:
            raise invalid_input(f"私信过长：{len(text)} 字（上限 1000）")
        confirm, defer = self._apply_mode("dm_send", confirm, defer, force)
        account = _account_mid()
        name = await self._user_name(uid)
        window = max(self.config.write.idempotency_window_s, 1)
        idem = _idem("dm.send", uid, account, {"text": text}, int(self.clock.now() // window))
        preview = {
            "dry_run": True,
            "action": "dm.send",
            "target": {"uid": uid, "name": name},
            "text": text if len(text) <= 200 else text[:199] + "…",
            "idem_key": idem,
            "next": "确认后带 confirm=true 重新调用",
        }
        if defer:
            return WriteResult(
                action="dm.send", status="pending_approval",
                approval_id=self._enqueue("dm_send", {"uid": uid, "text": text, "reason": reason}),
                preview=preview,
            )
        if not confirm:
            return WriteResult(action="dm.send", status="preview", preview=preview, idem_key=idem)

        def extract(raw: dict) -> tuple[bool, dict[str, Any]]:
            ok = raw.get("code", 0) == 0
            ids = {"msg_key": to_id(raw.get("msg_key"))} if raw.get("msg_key") else {}
            return ok, {"code": raw.get("code"), "ids": ids}

        async def verify() -> dict[str, dict[str, Any]]:
            # 刚发完就回读，不能拿发信前的 30s 缓存下结论
            self.transport.invalidate_prefix(f"dm.messages:{uid}:")
            recent = await dm_api.messages(uid, transport=self.transport)
            hit = next((m for m in recent if m.sender_uid == account and m.text == text), None)
            actual = hit.text if hit else (recent[-1].text if recent else "")
            return {"text": {"expected": text[:80], "actual": actual[:80], "ok": hit is not None}}

        return await self._run(
            action="dm.send", target_kind="user", target_id=uid, idem=idem,
            ctx=OpContext(my_text=text, target_name=name),
            call=lambda: dm_api.send(uid, text, transport=self.transport),
            extract=extract, verify=verify,
            uncertain_message="私信回执成功，但回读暂未看到该消息（可能有延迟）",
        )

    async def comment_add(
        self,
        bvid: str,
        text: str,
        *,
        root: str | None = None,
        parent: str | None = None,
        confirm: bool = False,
        defer: bool = False,
        force: bool = False,
        reason: str | None = None,
    ) -> WriteResult:
        bvid = _check_bvid(bvid)
        text = text.strip()
        if not text:
            raise invalid_input("评论内容不能为空")
        if len(text) > 1000:
            raise invalid_input(f"评论过长：{len(text)} 字（上限 1000）")
        confirm, defer = self._apply_mode("comment_add", confirm, defer, force)
        account = _account_mid()
        info = await video_api.info(bvid, transport=self.transport)
        ctx = OpContext(video_title=info.title, my_text=text)
        reply_to: dict[str, Any] | None = None
        if parent:
            reply_to = await self._snapshot_parent(bvid, parent)
            if reply_to:
                ctx.parent_author_mid = reply_to.get("mid") or None
                ctx.parent_author_name = reply_to.get("author") or None
                ctx.parent_text = reply_to.get("text") or None

        action = "comment.reply" if (root or parent) else "comment.create"
        window = max(self.config.write.idempotency_window_s, 1)
        idem = _idem(
            action, info.aid, account,
            {"text": text, "root": root, "parent": parent},
            int(self.clock.now() // window),
        )
        preview = {
            "dry_run": True,
            "action": action,
            "target": {"bvid": bvid, "title": info.title, "aid": info.aid},
            "content": text,
            "reply_to": reply_to,
            "idem_key": idem,
            "next": "确认后带 confirm=true 重新调用",
        }
        if defer:
            return WriteResult(
                action=action, status="pending_approval",
                approval_id=self._enqueue(
                    "comment_add",
                    {"bvid": bvid, "text": text, "root": root, "parent": parent, "reason": reason},
                ),
                preview=preview,
            )
        if not confirm:
            return WriteResult(action=action, status="preview", preview=preview, idem_key=idem)

        def extract(raw: dict) -> tuple[bool, dict[str, Any]]:
            data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
            rpid = data.get("rpid") or data.get("rpid_str")
            code = raw.get("code", 0)
            ok = code == 0 and bool(rpid)
            return ok, {"code": code, "ids": {"rpid": to_id(rpid)} if rpid else {}}

        return await self._run(
            action=action, target_kind="video", target_id=info.aid, idem=idem,
            ctx=ctx, cid=info.cid, root_id=root, parent_id=parent,
            request={"text": text, "reason": reason},
            call=lambda: act_api.comment_add(info.aid, text, root=root, parent=parent, transport=self.transport),
            extract=extract,
        )

    async def comment_delete(
        self,
        bvid: str,
        rpid: str,
        *,
        confirm: bool = False,
        defer: bool = False,
        force: bool = False,
        reason: str | None = None,
    ) -> WriteResult:
        bvid = _check_bvid(bvid)
        rpid = to_id(rpid)
        if not rpid.isdigit():
            raise invalid_input(f"rpid 必须是数字：{rpid!r}")
        confirm, defer = self._apply_mode("comment_delete", confirm, defer, force)
        account = _account_mid()
        info = await video_api.info(bvid, transport=self.transport)
        action = "comment.delete"
        window = max(self.config.write.idempotency_window_s, 1)
        idem = _idem(action, info.aid, account, {"rpid": rpid}, int(self.clock.now() // window))
        preview = {
            "dry_run": True, "action": action,
            "target": {"bvid": bvid, "title": info.title, "rpid": rpid},
            "idem_key": idem, "next": "确认后带 confirm=true 重新调用",
        }
        if defer:
            return WriteResult(
                action=action, status="pending_approval",
                approval_id=self._enqueue("comment_delete", {"bvid": bvid, "rpid": rpid, "reason": reason}),
                preview=preview,
            )
        if not confirm:
            return WriteResult(action=action, status="preview", preview=preview, idem_key=idem)

        async def do_delete() -> dict:
            raw = await act_api.comment_delete(info.aid, rpid, transport=self.transport)
            # 回执 code=0 不等于真的删掉（本机实测过“回执成功但评论仍在”），必须回读
            exists = await self._comment_exists(bvid, info.aid, rpid)
            return {"raw": raw, "exists": exists}

        def extract(payload: dict) -> tuple[bool, dict[str, Any]]:
            raw = payload.get("raw") or {}
            code = raw.get("code", 0)
            exists = bool(payload.get("exists"))
            ok = code == 0 and not exists
            return ok, {"code": code, "ids": {"rpid": rpid, "still_exists": exists}}

        return await self._run(
            action=action, target_kind="video", target_id=info.aid, idem=idem,
            ctx=OpContext(video_title=info.title, parent_text=f"删除评论 {rpid}"),
            cid=info.cid, parent_id=rpid, request={"rpid": rpid, "reason": reason},
            call=do_delete,
            extract=extract,
            uncertain_message="删除回执成功，但回读仍能找到该 rpid（可能未生效或审核延迟）",
        )

    async def dynamic_delete(
        self,
        dyn_id: str,
        *,
        confirm: bool = False,
        defer: bool = False,
        force: bool = False,
        reason: str | None = None,
    ) -> WriteResult:
        dyn_id = to_id(dyn_id)
        if not dyn_id.isdigit():
            raise invalid_input(f"dyn_id 必须是数字字符串：{dyn_id!r}")
        confirm, defer = self._apply_mode("dynamic_delete", confirm, defer, force)
        account = _account_mid()
        action = "dynamic.delete"
        window = max(self.config.write.idempotency_window_s, 1)
        idem = _idem(action, dyn_id, account, {}, int(self.clock.now() // window))
        preview = {
            "dry_run": True, "action": action,
            "target": {"dyn_id": dyn_id}, "idem_key": idem,
            "next": "确认后带 confirm=true 重新调用",
        }
        if defer:
            return WriteResult(
                action=action, status="pending_approval",
                approval_id=self._enqueue("dynamic_delete", {"dyn_id": dyn_id, "reason": reason}),
                preview=preview,
            )
        if not confirm:
            return WriteResult(action=action, status="preview", preview=preview, idem_key=idem)

        def extract(raw: dict) -> tuple[bool, dict[str, Any]]:
            return raw.get("code", 0) == 0, {"code": raw.get("code")}

        return await self._run(
            action=action, target_kind="dynamic", target_id=dyn_id, idem=idem,
            ctx=OpContext(), request={"reason": reason},
            call=lambda: act_api.dynamic_delete(dyn_id, transport=self.transport),
            extract=extract,
        )

    # ---------- 内部 ----------

    async def _readback(
        self, verify: VerifyFn
    ) -> tuple[bool | None, str | None, dict[str, Any]]:
        """写后回读核验。

        返回 (verified, message, verification)：
        - True  → 回读与预期一致；
        - False → 回执成功但回读不一致，message 写清期望/实际；
        - None  → 回读本身失败（网络/风控/结构异常），无法确认。

        verification 固定为 {"verified", "actual", "error"}，另可带动作特有的诊断字段
        （如 follow 的 relation_attribute），供审计 returned_ids["verification"] 使用。

        回读失败不是写失败：写请求已经发出去了，不能因为读不到就报 failed 或把异常抛给调用方。
        """
        try:
            checks = await verify()
        except BiliError as exc:
            return (
                None,
                f"回执成功但回读失败，无法确认：{exc.message}",
                {"verified": None, "actual": None, "error": exc.message},
            )
        actual = {name: item["actual"] for name, item in checks.items()}
        verification: dict[str, Any] = {
            "verified": all(item["ok"] for item in checks.values()),
            "actual": actual,
            "error": None,
        }
        for item in checks.values():
            verification.update(item.get("detail") or {})
        failed = [
            (f"{name} 期望 {item['expected']}，实际 {item['actual']}" if len(checks) > 1
             else f"期望 {item['expected']}，实际 {item['actual']}")
            for name, item in checks.items()
            if not item["ok"]
        ]
        if failed:
            return False, "回执成功但回读不一致：" + "；".join(failed), verification
        return True, None, verification

    async def _comment_exists(self, bvid: str, aid: str, rpid: str) -> bool:
        """回读确认评论是否还在；先让评论缓存失效，避免拿旧页下结论。"""
        try:
            self.transport.invalidate_prefix(f"video.comments:{aid}:")
        except Exception:
            pass
        for sort in ("time", "hot"):
            for page in (1, 2, 3, 4, 5):
                try:
                    page_obj = await video_api.comments(
                        bvid, page=page, sort=sort, transport=self.transport
                    )
                except BiliError:
                    return True  # 读不到时不能断言已删，按“可能还在”处理
                if any(item.rpid == rpid for item in page_obj.items):
                    return True
                if not page_obj.has_more:
                    break
        return False

    def _enqueue(self, action: str, args: dict[str, Any]) -> str:
        return approvals.enqueue(self.conn, action=action, args=args, now_ms=self._now_ms())

    async def _snapshot_parent(self, bvid: str, rpid: str) -> dict[str, Any] | None:
        """尽力而为：在热评/最新各前 3 页里找被回复的评论，快照作者与原文。"""
        target = to_id(rpid)
        for sort in ("hot", "time"):
            for page in (1, 2, 3):
                try:
                    page_obj: CommentPage = await video_api.comments(
                        bvid, page=page, sort=sort, transport=self.transport
                    )
                except BiliError:
                    return None
                for item in page_obj.items:
                    if item.rpid == target:
                        return {
                            "rpid": item.rpid,
                            "author": item.name,
                            "mid": item.mid,
                            "text": item.text,
                        }
                if not page_obj.has_more:
                    break
        return None


def _check_bvid(bvid: str) -> str:
    text = bvid.strip()
    if not is_bvid(text):
        raise invalid_input(f"不是合法的 BV 号：{bvid}", next="传 BV1xxxxxxxxx 形式")
    return text
