"""Shared authorization changes for the platform administrator and the operator CLI."""

import re
from dataclasses import dataclass
from datetime import date

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .accounts import service_cutoff
from .contracts import ApiError
from .db import iso, utc_now
from .faq_audio import FaqAudio
from .models import AuditEvent, Faq, Membership, Room, RoomGrant, User, Workspace
from .narration_audio import NarrationAudio
from .narration_models import NarrationScript
from .runtime import invalidate_live_access


PROVISION_ROOM_ACTION = "operator_provision_room"
REVOKE_ROOM_ACTION = "operator_revoke_room"


def owner_workspace_id(db: Session, user_id: str) -> str:
    """Resolve a merchant account's single owning workspace."""
    workspaces = list(db.scalars(select(Membership.workspace_id).join(
        User, User.id == Membership.user_id,
    ).where(User.id == user_id, User.role == "merchant", Membership.role == "owner").limit(2)))
    if len(workspaces) != 1:
        raise ApiError(404, "user_not_found", "未找到此商户的唯一所有者工作区")
    return workspaces[0]


@dataclass(frozen=True, slots=True)
class GrantChange:
    room_key: str
    authorization_ref: str
    valid_until: str | None = None
    playback: bool | None = None
    allow_model: bool | None = None
    restore_revoked: bool = False


def lock_audited_workspace(db: Session, workspace_id: str, actor_id: str, owner_id: str, *,
                           no_key_update: bool = False) -> bool:
    # Account changes lock user rows first; acquire audit references before the workspace.
    db.execute(select(User.id).where(User.id.in_((actor_id, owner_id))).order_by(User.id)
               .with_for_update(read=True, key_share=True)).all()
    return db.scalar(select(Workspace.id).where(Workspace.id == workspace_id)
                     .with_for_update(key_share=no_key_update)) is not None


def _locked_grant(db: Session, change: GrantChange, workspace_id: str, actor_id: str, owner_id: str,
                  grant_id: str | None, expected_revision: int | None) -> RoomGrant | None:
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,79}", change.room_key):
        raise ApiError(422, "invalid_room_key", "房间标识无效")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,119}", change.authorization_ref):
        raise ApiError(422, "invalid_authorization_ref", "需提供不含秘密或链接的审批编号")

    if not lock_audited_workspace(db, workspace_id, actor_id, owner_id):
        raise ApiError(404, "workspace_not_found", "工作区不存在")
    query = select(RoomGrant).where(RoomGrant.workspace_id == workspace_id,
                                    RoomGrant.platform == "douyin", RoomGrant.room_key == change.room_key)
    if grant_id is not None:
        query = query.where(RoomGrant.id == grant_id)
    grant = db.scalar(query.execution_options(populate_existing=True))
    if grant is None:
        if grant_id is not None or expected_revision is not None:
            raise ApiError(404, "room_grant_not_found", "工作区没有此房间的授权记录")
        return None
    if expected_revision is not None and grant.revision != expected_revision:
        raise ApiError(412, "room_grant_version_conflict", "房间授权版本已变化，请刷新后重试",
                       {"current_revision": grant.revision})
    return grant


def grant_snapshot(grant: RoomGrant) -> dict:
    return {"valid_until": iso(grant.valid_until), "allow_playback": grant.allow_playback,
            "allow_model": grant.allow_model, "revoked": grant.revoked_at is not None,
            "revision": grant.revision}


def _audit_grant(db: Session, grant: RoomGrant, action: str, reference: str, before: dict | None,
                 actor_id: str, owner_id: str, request_id: str) -> None:
    db.add(AuditEvent(
        actor_id=actor_id, target_id=owner_id, workspace_id=grant.workspace_id, action=action, request_id=request_id,
        changes={"record_id": grant.id, "room_key": grant.room_key, "authorization_ref": reference,
                 "before": before, "after": grant_snapshot(grant)},
    ))


def _check_restore(db: Session, grant: RoomGrant, change: GrantChange) -> None:
    if not change.restore_revoked:
        raise ApiError(409, "room_grant_revoked", "已撤销的授权需要显式恢复和新的审批编号")
    reused = db.scalar(select(AuditEvent.id).where(
        AuditEvent.workspace_id == grant.workspace_id, AuditEvent.action.in_((PROVISION_ROOM_ACTION, REVOKE_ROOM_ACTION)),
        AuditEvent.changes["record_id"].as_string() == grant.id,
        AuditEvent.changes["authorization_ref"].as_string() == change.authorization_ref,
    ).limit(1))
    if reused:
        raise ApiError(409, "room_grant_restore_approval_reused", "恢复已撤销授权须使用未用于该房间的新审批编号")


def provision_room(db: Session, change: GrantChange, workspace_id: str, *, actor_id: str, owner_id: str,
                   request_id: str, grant_id: str | None = None, expected_revision: int | None = None,
                   create_only: bool = False) -> RoomGrant:
    grant = _locked_grant(db, change, workspace_id, actor_id, owner_id, grant_id, expected_revision)
    try:
        selected = date.fromisoformat(change.valid_until)
    except (TypeError, ValueError) as exc:
        raise ApiError(422, "invalid_valid_until", "授权截止日期须为 YYYY-MM-DD") from exc
    if selected.isoformat() != change.valid_until:
        raise ApiError(422, "invalid_valid_until", "授权截止日期须为 YYYY-MM-DD")
    cutoff = service_cutoff(selected)

    before = None
    if grant is None:
        grant = RoomGrant(workspace_id=workspace_id, platform="douyin", room_key=change.room_key, allow_playback=False)
        db.add(grant)
    else:
        if create_only:
            raise ApiError(409, "room_grant_already_exists", "本工作区已录入此房间授权")
        before = grant_snapshot(grant)
        if grant.revoked_at is not None:
            _check_restore(db, grant, change)
            grant.allow_playback = False
            grant.allow_model = False
            grant.revoked_at = None
        grant.revision += 1
    if change.playback is not None:
        grant.allow_playback = change.playback
    if change.allow_model is not None:
        grant.allow_model = change.allow_model
    grant.valid_until = cutoff
    if before and before["allow_playback"] and not before["revoked"] and not grant.allow_playback:
        invalidate_live_access(db, workspace_id, reason="authorization_revoked", room_key=grant.room_key, mode="attended")
    db.flush()
    _audit_grant(db, grant, PROVISION_ROOM_ACTION, change.authorization_ref, before, actor_id, owner_id, request_id)
    return grant


def revoke_room(db: Session, change: GrantChange, workspace_id: str, *, actor_id: str, owner_id: str,
                request_id: str, grant_id: str | None = None, expected_revision: int | None = None) -> RoomGrant:
    grant = _locked_grant(db, change, workspace_id, actor_id, owner_id, grant_id, expected_revision)
    if grant is None:
        raise ApiError(404, "room_grant_not_found", "工作区没有此房间的授权记录")
    if grant.revoked_at is not None:
        return grant

    before = grant_snapshot(grant)
    grant.revoked_at = utc_now()
    grant.revision += 1
    invalidate_live_access(db, workspace_id, reason="authorization_revoked", room_key=grant.room_key)
    rooms = select(Room.id).where(Room.workspace_id == workspace_id, Room.platform == grant.platform,
                                  Room.room_key == grant.room_key)
    faq_ids = select(Faq.id).where(Faq.workspace_id == workspace_id, Faq.room_id.in_(rooms))
    db.execute(delete(FaqAudio).where(FaqAudio.faq_id.in_(faq_ids)))
    script_ids = select(NarrationScript.id).where(NarrationScript.workspace_id == workspace_id,
                                                 NarrationScript.room_id.in_(rooms))
    db.execute(delete(NarrationAudio).where(NarrationAudio.script_id.in_(script_ids)))
    _audit_grant(db, grant, REVOKE_ROOM_ACTION, change.authorization_ref, before, actor_id, owner_id, request_id)
    return grant
