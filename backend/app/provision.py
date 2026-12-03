"""Manage approved room grants and MiniMax voices from a trusted database operator shell."""

import argparse
import os
import sys
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .config import Settings
from .contracts import ApiError
from .db import create_engine_for, new_id, reserve_sqlite_writer
from .models import AuditEvent, Membership, User, VoiceProfile
from .room_grants import lock_audited_workspace
from .security import normalize_username


class ProvisionError(Exception):
    pass


def parser_for_provisioning() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.provision",
        description="从受信任的运维环境录入已确认获准的直播资源。数据库由 ZBZS_DATABASE_URL 指定。",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    voice = commands.add_parser("voice", help="录入或更新工作区内的获准音色")
    voice.add_argument("--workspace", required=True, help="工作区 UUID 或唯一的商户所有者登录名")
    voice.add_argument("--actor", required=True, help="负责本次操作的平台管理员登录名")
    voice.add_argument("--provider-voice-id", required=True, help="供应商控制台中已获准使用的音色 ID")
    voice.add_argument("--label", required=True, help="商户端展示名称")
    voice.add_argument("--provider", choices=("minimax", "aliyun_cosyvoice", "qwen_tts"), default="minimax",
                       help="音色供应商标识")
    voice.add_argument("--model", default=None, help="供应商模型标识")
    voice.add_argument("--enable", action="store_true", help="明确重新启用已关闭的音色")
    return parser


def resolve_scope(db: Session, actor_name: str, selector: str, *, lock: bool = True) -> tuple[str, str, str]:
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
    if lock and not lock_audited_workspace(db, workspace_id, actor_id, owner_id):
        raise ProvisionError("工作区不存在")
    return actor_id, workspace_id, owner_id


def record_voice_profile(db: Session, workspace_id: str, provider_voice_id: str, label: str, *,
                         provider: str = "minimax", model: str | None = None,
                         update_existing: bool = False, enable: bool = False) -> tuple[VoiceProfile, dict]:
    if provider not in {"minimax", "aliyun_cosyvoice", "qwen_tts"}:
        raise ApiError(422, "invalid_voice_provider", "音色供应商无效")
    provider_id = provider_voice_id.strip()
    label = label.strip()
    if not provider_id or len(provider_id) > 100 or not provider_id.isprintable():
        raise ApiError(422, "invalid_provider_voice_id", "音色 ID 无效")
    if not label or len(label) > 100 or not label.isprintable():
        raise ApiError(422, "invalid_voice_label", "音色名称无效")
    model = model.strip() if model is not None else None
    if model is not None and (not model or len(model) > 80 or not model.isprintable()):
        raise ApiError(422, "invalid_voice_model", "音色模型无效")
    voice = db.scalar(select(VoiceProfile).where(VoiceProfile.workspace_id == workspace_id,
                                                 VoiceProfile.provider_voice_id == provider_id))
    beforehand = None
    if voice is None:
        voice = VoiceProfile(workspace_id=workspace_id, provider_voice_id=provider_id, label=label,
                             provider=provider, model=model, enabled=True)
        db.add(voice)
    else:
        if not update_existing:
            raise ApiError(409, "voice_profile_already_exists", "该工作区已录入这个音色 ID。")
        beforehand = {"enabled": voice.enabled}
        voice.label = label
        voice.provider = provider
        voice.model = model
        if enable and not voice.enabled:
            voice.enabled = True
            voice.availability_revision += 1
    db.flush()
    return voice, {"record_id": voice.id, "voice_label": voice.label, "provider": voice.provider,
                   "model": voice.model,
                   "before": beforehand, "after": {"enabled": voice.enabled}}


def provision_voice(db: Session, args: argparse.Namespace, workspace_id: str) -> tuple[str, dict]:
    voice, changes = record_voice_profile(db, workspace_id, args.provider_voice_id, args.label,
                                          provider=args.provider, model=args.model,
                                          update_existing=True, enable=args.enable)
    return voice.id, changes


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
                actor_id, workspace_id, owner_id = resolve_scope(db, args.actor, args.workspace, lock=True)
                request_id = new_id()
                record_id, changes = provision_voice(db, args, workspace_id)
                db.add(AuditEvent(actor_id=actor_id, target_id=owner_id, workspace_id=workspace_id,
                                  action="operator_provision_voice", request_id=request_id, changes=changes))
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
