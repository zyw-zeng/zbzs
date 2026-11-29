"""Platform administrator controls for approved merchant room grants."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field, StrictBool, field_validator
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from .accounts import Input, REDACT_HEADERS
from .contracts import ApiError, success
from .db import as_utc, get_db, iso, utc_now
from .models import Membership, Room, RoomGrant, User
from .mutations import idempotent, require_etag
from .room_grants import GrantChange, provision_room, revoke_room
from .security import Principal, require_admin


router = APIRouter(prefix="/admin/users/{user_id}/room-grants")
Admin = Annotated[Principal, Depends(require_admin)]
Db = Annotated[Session, Depends(get_db)]
VERSION_CONFLICT = "room_grant_version_conflict"


class ApprovalInput(Input):
    authorization_ref: str = Field(min_length=1, max_length=120)


class GrantValidity(ApprovalInput):
    valid_until: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


class CreateRoomGrant(GrantValidity):
    room_key: str = Field(min_length=1, max_length=80)
    allow_playback: StrictBool = False
    allow_model: StrictBool = False


class EditRoomGrant(GrantValidity):
    allow_playback: StrictBool | None = None
    allow_model: StrictBool | None = None
    restore_revoked: StrictBool = False

    @field_validator("allow_playback", "allow_model")
    @classmethod
    def present_permission_is_boolean(cls, value: bool | None) -> bool:
        if value is None:
            raise ValueError("权限必须为布尔值")
        return value


def owner_workspace_id(db: Session, user_id: str) -> str:
    workspaces = list(db.scalars(select(Membership.workspace_id).join(
        User, User.id == Membership.user_id,
    ).where(User.id == user_id, User.role == "merchant", Membership.role == "owner").limit(2)))
    if len(workspaces) != 1:
        raise ApiError(404, "user_not_found", "未找到此商户的唯一所有者工作区")
    return workspaces[0]


def grant_rows(workspace_id: str):
    return select(RoomGrant, Room.label).outerjoin(Room, and_(
        Room.workspace_id == RoomGrant.workspace_id, Room.platform == RoomGrant.platform,
        Room.room_key == RoomGrant.room_key,
    )).where(RoomGrant.workspace_id == workspace_id, RoomGrant.platform == "douyin")


def read_grant(db: Session, workspace_id: str, grant_id: str):
    row = db.execute(grant_rows(workspace_id).where(
        RoomGrant.id == grant_id,
    ).execution_options(populate_existing=True)).one_or_none()
    if row is None:
        raise ApiError(404, "room_grant_not_found", "工作区没有此房间的授权记录")
    return row


def grant_data(grant: RoomGrant, room_label: str | None, now: datetime) -> dict:
    status = "active"
    if grant.revoked_at is not None:
        status = "revoked"
    elif grant.valid_until is not None and as_utc(grant.valid_until) <= now:
        status = "expired"
    return {
        "id": grant.id, "room_key": grant.room_key, "room_label": room_label, "status": status,
        "valid_until": iso(grant.valid_until), "revoked_at": iso(grant.revoked_at),
        "allow_playback": grant.allow_playback, "allow_model": grant.allow_model,
        "etag": f'"room-grant-{grant.id}-{grant.revision}"',
    }


def grant_result(db: Session, grant: RoomGrant, status: int):
    row = read_grant(db, grant.workspace_id, grant.id)
    data = grant_data(*row, utc_now())
    return status, data, {"ETag": data["etag"], **REDACT_HEADERS}


@router.get("")
def list_room_grants(user_id: str, request: Request, db: Db, _admin: Admin,
                     limit: int = Query(default=30, ge=1, le=100),
                     cursor: str | None = Query(default=None, min_length=1, max_length=100),
                     room_key: str | None = Query(default=None, min_length=1, max_length=100)):
    query = grant_rows(owner_workspace_id(db, user_id))
    if cursor is not None:
        query = query.where(RoomGrant.room_key > cursor)
    if room_key is not None:
        query = query.where(RoomGrant.room_key == room_key)
    rows = db.execute(query.order_by(RoomGrant.room_key).limit(limit + 1)).all()
    now = utc_now()
    return success(request, {
        "items": [grant_data(grant, label, now) for grant, label in rows[:limit]],
        "next_cursor": rows[limit - 1][0].room_key if len(rows) > limit else None,
    }, headers=REDACT_HEADERS)


@router.post("")
def create_room_grant(user_id: str, payload: CreateRoomGrant, request: Request, db: Db, admin: Admin):
    workspace_id = owner_workspace_id(db, user_id)

    def mutate():
        change = GrantChange(room_key=payload.room_key, authorization_ref=payload.authorization_ref,
                             valid_until=payload.valid_until, playback=payload.allow_playback,
                             allow_model=payload.allow_model)
        grant = provision_room(db, change, workspace_id, actor_id=admin.user_id, owner_id=user_id,
                               request_id=request.state.request_id, create_only=True)
        return grant_result(db, grant, 201)

    return idempotent(request, db, admin, f"admin.room_grants.create.{workspace_id}",
                      payload.model_dump(mode="json"), mutate, secret=True)


def change_room_grant(user_id: str, grant_id: str, payload: ApprovalInput,
                      request: Request, db: Session, admin: Principal):
    workspace_id = owner_workspace_id(db, user_id)
    grant, label = read_grant(db, workspace_id, grant_id)
    if_match = request.headers.get("if-match", "").strip()
    if not if_match:
        raise ApiError(428, "if_match_required", "请先读取当前版本，再附上 If-Match 保存")
    editing = isinstance(payload, EditRoomGrant)
    action = "update" if editing else "revoke"

    def mutate():
        current = grant_data(grant, label, utc_now())
        require_etag(request, current["etag"], {"current": current, "current_revision": grant.revision}, VERSION_CONFLICT)
        change = GrantChange(room_key=grant.room_key, authorization_ref=payload.authorization_ref,
                             valid_until=payload.valid_until if editing else None,
                             playback=payload.allow_playback if editing else None,
                             allow_model=payload.allow_model if editing else None,
                             restore_revoked=payload.restore_revoked if editing else False)
        apply_change = provision_room if editing else revoke_room
        try:
            updated = apply_change(db, change, workspace_id, actor_id=admin.user_id, owner_id=user_id,
                                   request_id=request.state.request_id, grant_id=grant_id,
                                   expected_revision=grant.revision)
        except ApiError as error:
            if error.code != VERSION_CONFLICT:
                raise
            latest = grant_data(*read_grant(db, workspace_id, grant_id), utc_now())
            raise ApiError(error.status, error.code, error.message, {**error.details, "current": latest}) from error
        return grant_result(db, updated, 200)

    return idempotent(request, db, admin, f"admin.room_grants.{action}.{workspace_id}.{grant_id}",
                      {**payload.model_dump(mode="json"), "if_match": if_match}, mutate, secret=True)


@router.patch("/{grant_id}")
def update_room_grant(user_id: str, grant_id: str, payload: EditRoomGrant, request: Request, db: Db, admin: Admin):
    return change_room_grant(user_id, grant_id, payload, request, db, admin)


@router.post("/{grant_id}/revoke")
def revoke_room_grant(user_id: str, grant_id: str, payload: ApprovalInput, request: Request, db: Db, admin: Admin):
    return change_room_grant(user_id, grant_id, payload, request, db, admin)
