"""Manage approved room grants and MiniMax voices from a trusted database operator shell."""

import argparse
import os
import re
import sys
from datetime import date
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .accounts import service_cutoff
from .config import Settings
from .contracts import ApiError
from .db import create_engine_for, iso, new_id, reserve_sqlite_writer, utc_now
from .faq_audio import FaqAudio
from .models import AuditEvent, Faq, Membership, Room, RoomGrant, User, VoiceProfile, Workspace
from .narration_audio import NarrationAudio
from .narration_models import NarrationScript
from .runtime import invalidate_live_access
from .security import normalize_username


class ProvisionError(Exception):
    pass


def parser_for_provisioning() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.provision",
        description="从受信任的运维环境录入已确认获准的直播资源。数据库由 ZBZS_DATABASE_URL 指定。",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    room = commands.add_parser("room-grant", help="录入或续期已获准的抖音房间")
    revoke = commands.add_parser("room-revoke", help="撤销指定工作区的抖音房间授权")
    voice = commands.add_parser("voice", help="录入或更新工作区内的 MiniMax 音色")
    for command in (room, revoke, voice):
        command.add_argument("--workspace", required=True, help="工作区 UUID 或唯一的商户所有者登录名")
        command.add_argument("--actor", required=True, help="负责本次操作的平台管理员登录名")
    for command in (room, revoke):
        command.add_argument("--room-key", required=True, help="抖音网页房间标识")
        command.add_argument("--authorization-ref", required=True, help="已核实的非密审批编号，随操作入审计")
    room.add_argument("--valid-until", required=True, help="按北京时间包含该日的有效期，格式 YYYY-MM-DD")
    playback = room.add_mutually_exclusive_group()
    playback.add_argument("--allow-playback", dest="playback", action="store_const", const=True,
                          help="审批明确允许直播出声")
    playback.add_argument("--shadow-only", dest="playback", action="store_const", const=False,
                          help="限制为影子模式")
    model = room.add_mutually_exclusive_group()
    model.add_argument("--allow-model", dest="allow_model", action="store_const", const=True,
                       help="审批明确允许将筛选后的问题及主题交给外部模型")
    model.add_argument("--deny-model", dest="allow_model", action="store_const", const=False,
                       help="撤销此房间的外部模型用途")
    room.add_argument("--restore-revoked", action="store_true", help="凭新审批编号恢复已撤销记录")
    voice.add_argument("--provider-voice-id", required=True, help="MiniMax 控制台已获准使用的音色 ID")
    voice.add_argument("--label", required=True, help="商户端展示名称")
    voice.add_argument("--enable", action="store_true", help="明确重新启用已关闭的音色")
    return parser


def resolve_scope(db: Session, actor_name: str, selector: str) -> tuple[str, str, str]:
    actor_id = db.scalar(select(User.id).where(User.username == normalize_username(actor_name),
                                               User.role == "platform_admin"))
    if actor_id is None:
        raise ProvisionError("指定操作者不是有效的平台管理员")
    selector = selector.strip()
    try:
        workspace_id = str(UUID(selector))
    except ValueError:
        workspace_id = None
    owner = select(Membership.workspace_id, Membership.user_id).join(User, User.id == Membership.user_id).where(
        Membership.role == "owner", User.role == "merchant",
    )
    if workspace_id is not None:
        owner = owner.where(Membership.workspace_id == workspace_id)
    else:
        owner = owner.where(User.username == normalize_username(selector))
    owners = db.execute(owner.limit(2)).all()
    if len(owners) != 1:
        raise ProvisionError("必须匹配到唯一的商户工作区及所有者")
    workspace_id, owner_id = owners[0]
    # Serialize operator updates per workspace so concurrent upserts preserve the same resource identity.
    locked = db.scalar(select(Workspace.id).where(Workspace.id == workspace_id).with_for_update())
    if locked is None:
        raise ProvisionError("工作区不存在")
    return actor_id, workspace_id, owner_id


def checked_grant(db: Session, args: argparse.Namespace, workspace_id: str) -> RoomGrant | None:
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,79}", args.room_key):
        raise ProvisionError("房间标识无效")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,119}", args.authorization_ref):
        raise ProvisionError("需提供不含秘密或链接的审批编号")
    return db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == workspace_id,
                                             RoomGrant.platform == "douyin", RoomGrant.room_key == args.room_key))


def grant_snapshot(grant: RoomGrant) -> dict:
    return {"valid_until": iso(grant.valid_until), "allow_playback": grant.allow_playback,
            "allow_model": grant.allow_model, "revoked": grant.revoked_at is not None}


def provision_room(db: Session, args: argparse.Namespace, workspace_id: str) -> tuple[str, dict]:
    grant = checked_grant(db, args, workspace_id)
    try:
        selected = date.fromisoformat(args.valid_until)
    except ValueError as exc:
        raise ProvisionError("授权截止日期须为 YYYY-MM-DD") from exc
    if selected.isoformat() != args.valid_until:
        raise ProvisionError("授权截止日期须为 YYYY-MM-DD")
    cutoff = service_cutoff(selected)
    beforehand = None
    if grant is None:
        grant = RoomGrant(workspace_id=workspace_id, platform="douyin", room_key=args.room_key,
                          allow_playback=False)
        db.add(grant)
    else:
        beforehand = grant_snapshot(grant)
        if grant.revoked_at is not None:
            if not args.restore_revoked:
                raise ProvisionError("已撤销的授权需要显式恢复和新的审批编号")
            audits = db.scalars(select(AuditEvent).where(
                AuditEvent.workspace_id == workspace_id,
                AuditEvent.action.in_(("operator_provision_room", "operator_revoke_room")),
            ))
            if any(event.changes.get("record_id") == grant.id
                   and event.changes.get("authorization_ref") == args.authorization_ref for event in audits):
                raise ProvisionError("恢复已撤销授权须使用未用于该房间的新审批编号")
            if args.playback is None:
                grant.allow_playback = False
            if args.allow_model is None:
                grant.allow_model = False
            grant.revoked_at = None
    if args.playback is not None:
        grant.allow_playback = args.playback
    if args.allow_model is not None:
        grant.allow_model = args.allow_model
    grant.valid_until = cutoff
    db.flush()
    return grant.id, {"record_id": grant.id, "room_key": grant.room_key,
                      "authorization_ref": args.authorization_ref, "before": beforehand,
                      "after": grant_snapshot(grant)}


def revoke_room(db: Session, args: argparse.Namespace, workspace_id: str) -> tuple[str, dict | None]:
    grant = checked_grant(db, args, workspace_id)
    if grant is None:
        raise ProvisionError("工作区没有此房间的授权记录")
    if grant.revoked_at is not None:
        return grant.id, None
    beforehand = grant_snapshot(grant)
    grant.revoked_at = utc_now()
    invalidate_live_access(db, workspace_id, reason="authorization_revoked", room_key=grant.room_key)
    rooms = select(Room.id).where(
        Room.workspace_id == workspace_id,
        Room.platform == grant.platform, Room.room_key == grant.room_key,
    )
    faq_ids = select(Faq.id).where(Faq.workspace_id == workspace_id, Faq.room_id.in_(rooms))
    db.execute(delete(FaqAudio).where(FaqAudio.faq_id.in_(faq_ids)))
    script_ids = select(NarrationScript.id).where(NarrationScript.workspace_id == workspace_id,
                                                   NarrationScript.room_id.in_(rooms))
    db.execute(delete(NarrationAudio).where(NarrationAudio.script_id.in_(script_ids)))
    return grant.id, {"record_id": grant.id, "room_key": grant.room_key,
                      "authorization_ref": args.authorization_ref, "before": beforehand,
                      "after": grant_snapshot(grant)}


def provision_voice(db: Session, args: argparse.Namespace, workspace_id: str) -> tuple[str, dict]:
    provider_id = args.provider_voice_id.strip()
    label = args.label.strip()
    if not provider_id or len(provider_id) > 100 or not provider_id.isprintable():
        raise ProvisionError("音色 ID 无效")
    if not label or len(label) > 100 or not label.isprintable():
        raise ProvisionError("音色名称无效")
    voice = db.scalar(select(VoiceProfile).where(VoiceProfile.workspace_id == workspace_id,
                                                 VoiceProfile.provider_voice_id == provider_id))
    beforehand = None
    if voice is None:
        voice = VoiceProfile(workspace_id=workspace_id, provider_voice_id=provider_id, label=label, enabled=True)
        db.add(voice)
    else:
        beforehand = {"enabled": voice.enabled}
        voice.label = label
        if args.enable:
            voice.enabled = True
    db.flush()
    return voice.id, {"record_id": voice.id, "before": beforehand, "after": {"enabled": voice.enabled}}


def main(argv: list[str] | None = None, *, settings: Settings | None = None) -> int:
    args = parser_for_provisioning().parse_args(argv)
    if settings is None and not os.getenv("ZBZS_DATABASE_URL"):
        print("请显式设置目标数据库环境变量 ZBZS_DATABASE_URL。", file=sys.stderr)
        return 2
    try:
        engine = create_engine_for(settings or Settings.from_env())
        try:
            with Session(engine) as db, db.begin():
                reserve_sqlite_writer(db)
                actor_id, workspace_id, owner_id = resolve_scope(db, args.actor, args.workspace)
                if args.command == "room-grant":
                    record_id, changes = provision_room(db, args, workspace_id)
                    action = "operator_provision_room"
                elif args.command == "room-revoke":
                    record_id, changes = revoke_room(db, args, workspace_id)
                    action = "operator_revoke_room"
                else:
                    record_id, changes = provision_voice(db, args, workspace_id)
                    action = "operator_provision_voice"
                if changes is not None:
                    db.add(AuditEvent(actor_id=actor_id, target_id=owner_id, workspace_id=workspace_id,
                                      action=action, request_id=new_id(), changes=changes))
        finally:
            engine.dispose()
    except (ApiError, ProvisionError) as error:
        print(f"未写入：{error}", file=sys.stderr)
        return 2
    except SQLAlchemyError:
        print("未写入：数据库操作失败，请核对连接、迁移及并发操作。", file=sys.stderr)
        return 1
    print(f"写入成功 {record_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
