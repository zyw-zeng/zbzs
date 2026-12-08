import re
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .accounts import Input, REDACT_HEADERS, ReasonInput, pack_cursor, unpack_cursor
from .adapters.douyinlive import DouyinLiveAdapter, SourceUnavailable
from .authorization_window import authorization_window
from .contracts import ApiError, success
from .db import as_utc, get_db, iso, reserve_sqlite_writer, utc_now
from .faq_audio import FaqAudio
from .models import (AuditEvent, Faq, FallbackReply, FaqVersion, Installation, Model, Room, RoomGrant, VoicePool, VoiceProfile, Workspace, WorkspaceSettings, WorkspaceVoiceAssignment, WorkspaceModel,
                     active_room_grant_filter, get_active_room_grant)
from .mutations import idempotent, invalidate_live, require_etag
from .runtime import lock_installation
from .runtime_models import DeviceSignal
from .security import Principal, get_principal, issue_access, require_android, require_merchant


router = APIRouter()
PRIVATE_ROOM_HEADERS = {"Cache-Control": "private, no-store"}


class RoomInput(Input):
    room_key: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    label: str = Field(min_length=1, max_length=100)
    authorization_ref: str | None = Field(default=None, max_length=36)
    prefer_as_default: bool = Field(default=False, strict=True)


class ConnectRoomInput(Input):
    link: str = Field(min_length=1, max_length=200)


def extract_room_key(link: str) -> str:
    """从直播间链接或原始房间号中提取 douyinLive 的 room_key。"""
    value = link.strip()
    if "://" in value:
        segments = [segment for segment in urlsplit(value).path.split("/") if segment]
        if not segments:
            raise ApiError(422, "invalid_room_link", "无法从直播间链接中识别房间号。")
        value = segments[-1]
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", value):
        raise ApiError(422, "invalid_room_link", "房间号格式不正确。")
    return value


class SettingsInput(Input):
    default_room_id: str | None = Field(default=None, min_length=1, max_length=36)
    voice_profile_id: str | None = Field(default=None, min_length=1, max_length=36)
    reply_model_mode: Literal["off", "observe", "assist"] = "off"


class FaqInput(Input):
    room_id: str = Field(min_length=1, max_length=36)
    question: str = Field(min_length=1, max_length=200)
    answer: str = Field(min_length=1, max_length=1000)


class EditFaqInput(Input):
    question: str | None = Field(default=None, min_length=1, max_length=200)
    answer: str | None = Field(default=None, min_length=1, max_length=1000)


class InstallationInput(Input):
    installation_id: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_.-]+$")
    label: str = Field(min_length=1, max_length=120)


def owned_row(db: Session, model, row_id: str, workspace_id: str, *, lock: bool = False):
    query = select(model).where(model.id == row_id, model.workspace_id == workspace_id)
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise ApiError(404, "resource_not_found", "资源不存在")
    return row


def authorized_room(db: Session, room_id: str, workspace_id: str) -> Room:
    room = owned_row(db, Room, room_id, workspace_id)
    if not get_active_room_grant(db, workspace_id, room.room_key, room.platform):
        raise ApiError(403, "room_authorization_required", "房间没有有效授权")
    return room


def room_data(room: Room, grant: RoomGrant | None, account_until: datetime | None) -> dict:
    window = authorization_window(account_until, grant.valid_until) if grant is not None else None
    return {"id": room.id, "room_key": room.room_key, "label": room.label, "authorized": grant is not None,
            "allow_playback": grant.allow_playback if grant is not None else None,
            "authorization_window": window.to_dict() if window is not None else None}


@router.get("/rooms")
def list_rooms(request: Request, limit: int = Query(default=100, ge=1, le=100),
               cursor: str | None = Query(default=None, max_length=36),
               principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    query = select(Room, RoomGrant).outerjoin(RoomGrant, and_(
        RoomGrant.workspace_id == Room.workspace_id, RoomGrant.platform == Room.platform,
        RoomGrant.room_key == Room.room_key, active_room_grant_filter(utc_now()),
    )).where(Room.workspace_id == principal.workspace_id)
    if cursor:
        query = query.where(Room.id > cursor)
    rows = db.execute(query.order_by(Room.id).limit(limit + 1)).all()
    items = [room_data(room, grant, principal.valid_until) for room, grant in rows[:limit]]
    next_cursor = rows[limit - 1][0].id if len(rows) > limit else None
    return success(request, {"items": items, "next_cursor": next_cursor}, headers=PRIVATE_ROOM_HEADERS)


@router.get("/rooms/eligible")
def eligible_rooms(request: Request, limit: int = Query(default=50, ge=1, le=100),
                   cursor: str | None = Query(default=None, min_length=1, max_length=100),
                   principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    already_bound = select(Room.id).where(
        Room.workspace_id == RoomGrant.workspace_id, Room.platform == RoomGrant.platform,
        Room.room_key == RoomGrant.room_key,
    ).exists()
    query = select(RoomGrant.room_key, RoomGrant.allow_playback, RoomGrant.valid_until).where(
        RoomGrant.workspace_id == principal.workspace_id, RoomGrant.platform == "douyin",
        active_room_grant_filter(utc_now()), ~already_bound,
    )
    if cursor is not None:
        query = query.where(RoomGrant.room_key > cursor)
    rows = db.execute(query.order_by(RoomGrant.room_key).limit(limit + 1)).all()
    items = [{"room_key": key, "allow_playback": playback, "valid_until": iso(cutoff)}
             for key, playback, cutoff in rows[:limit]]
    marker = rows[limit - 1].room_key if len(rows) > limit else None
    return success(request, {"items": items, "next_cursor": marker}, headers=REDACT_HEADERS)


@router.post("/rooms")
def add_room(payload: RoomInput, request: Request, principal: Principal = Depends(require_merchant),
             db: Session = Depends(get_db)):
    def mutate():
        workspace_id = principal.workspace_id
        # Match the grant writer's lock order: the idempotency row references the user before the workspace lock.
        db.scalar(select(Workspace.id).where(Workspace.id == workspace_id).with_for_update(read=True))
        settings = get_shared(db, workspace_id, lock=True) if payload.prefer_as_default else None
        db.expire_all()
        current_actor = require_merchant(get_principal(request, db))
        grant = get_active_room_grant(db, workspace_id, payload.room_key)
        if not grant or (payload.authorization_ref and grant.id != payload.authorization_ref):
            raise ApiError(403, "room_authorization_required", "房间没有经过该工作区的授权")
        room = Room(workspace_id=workspace_id, room_key=grant.room_key, label=payload.label, platform=grant.platform)
        try:
            with db.begin_nested():
                db.add(room)
                db.flush()
        except IntegrityError as exc:
            raise ApiError(409, "room_already_added", "本工作区已添加此房间") from exc
        now = utc_now()
        if grant.valid_until is not None and as_utc(grant.valid_until) <= now:
            raise ApiError(403, "room_authorization_required", "房间没有经过该工作区的授权")
        if settings is not None and settings.default_room_id is None:
            settings.default_room_id = room.id
            settings.revision += 1
            settings.updated_at = now
        return 201, room_data(room, grant, current_actor.valid_until), PRIVATE_ROOM_HEADERS

    # A missing or false preference has the same digest as clients before this field existed.
    excluded = None if payload.prefer_as_default else {"prefer_as_default"}
    response = idempotent(request, db, principal, "merchant.add_room", payload.model_dump(exclude=excluded), mutate)
    response.headers.update(PRIVATE_ROOM_HEADERS)
    return response


def _connect_room_db(request: Request, principal: Principal, room_key: str) -> dict:
    with request.app.state.session_factory.begin() as db:
        reserve_sqlite_writer(db)
        workspace_id = principal.workspace_id
        grant = get_active_room_grant(db, workspace_id, room_key)
        if grant is None:
            grant = RoomGrant(workspace_id=workspace_id, room_key=room_key, platform="douyin",
                              allow_playback=True, allow_model=True)
            db.add(grant)
            db.flush()
        room = db.scalar(select(Room).where(Room.workspace_id == workspace_id, Room.room_key == room_key,
                                            Room.platform == "douyin"))
        if room is None:
            room = Room(workspace_id=workspace_id, room_key=room_key, label=f"直播间 {room_key}", platform="douyin")
            db.add(room)
            db.flush()
        settings = get_shared(db, workspace_id, lock=True)
        if settings.default_room_id != room.id:
            settings.default_room_id = room.id
            settings.revision += 1
            settings.updated_at = utc_now()
        return {"room": room_data(room, grant, principal.valid_until)}


@router.post("/rooms/connect")
async def connect_room(payload: ConnectRoomInput, request: Request, principal: Principal = Depends(require_merchant)):
    """通过直播间链接连接 douyinLive，验证直播中后设为默认直播间。"""
    room_key = extract_room_key(payload.link)
    state = request.app.state
    if state.runtime_source is None:
        raise ApiError(503, "source_not_configured", "评论源尚未配置，无法连接直播间。")
    source = state.runtime_source
    try:
        adapter = DouyinLiveAdapter(source.http_url, source.ws_url, source.api_key,
                                    timestamp_unit=source.timestamp_unit, timestamp_field=source.timestamp_field)
    except ValueError:
        raise ApiError(503, "source_not_configured", "评论源配置无效。") from None
    try:
        probe = await adapter.probe(room_key)
    except SourceUnavailable:
        raise ApiError(502, "source_unavailable", "评论源暂时不可用，请稍后重试。") from None
    if probe.status != "online":
        raise ApiError(422, "room_not_online", "直播间未开播或不存在，请确认直播间正在直播。")
    result = await run_in_threadpool(_connect_room_db, request, principal, room_key)
    return success(request, result, headers=PRIVATE_ROOM_HEADERS)


@router.get("/voice-profiles")
def list_voices(request: Request, principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    workspace_id = principal.workspace_id
    assigned_ids = db.scalars(select(WorkspaceVoiceAssignment.voice_pool_id)
                              .where(WorkspaceVoiceAssignment.workspace_id == workspace_id)).all()
    if assigned_ids:
        voices = db.scalars(select(VoicePool).where(VoicePool.id.in_(assigned_ids), VoicePool.enabled.is_(True))
                            .order_by(VoicePool.label)).all()
        return success(request, {"items": [{"id": v.id, "label": v.label, "provider": v.provider,
                                            "provider_voice_id": v.provider_voice_id, "model": v.model}
                                           for v in voices], "next_cursor": None})
    # 兼容：尚未分配全局音色时回退到旧 per-workspace 音色
    voices = db.scalars(select(VoiceProfile).where(VoiceProfile.workspace_id == workspace_id,
                                                   VoiceProfile.enabled.is_(True)).order_by(VoiceProfile.label))
    return success(request, {"items": [{"id": voice.id, "label": voice.label, "provider": voice.provider,
                                         "provider_voice_id": voice.provider_voice_id, "model": voice.model}
                                        for voice in voices], "next_cursor": None})


def settings_data(settings: WorkspaceSettings) -> dict:
    return {"default_room_id": settings.default_room_id, "voice_profile_id": settings.voice_profile_id,
            "reply_model_mode": settings.reply_model_mode, "agent_provider": settings.agent_provider,
            "agent_app_id": settings.agent_app_id, "agent_fallback_mode": settings.agent_fallback_mode,
            "revision": settings.revision, "updated_at": iso(settings.updated_at)}


def settings_tag(settings: WorkspaceSettings) -> str:
    return f'"live-settings-{settings.revision}"'


def get_shared(db: Session, workspace_id: str, *, lock: bool = False) -> WorkspaceSettings:
    query = select(WorkspaceSettings).where(WorkspaceSettings.workspace_id == workspace_id)
    settings = db.scalar(query.with_for_update() if lock else query)
    if settings is None:
        raise ApiError(404, "settings_not_found", "未找到工作区配置")
    return settings


def bound_model(db: Session, workspace_id: str) -> dict | None:
    binding = db.get(WorkspaceModel, workspace_id)
    if binding is None:
        return None
    model = db.get(Model, binding.model_id)
    if model is None:
        return None
    return {"id": model.id, "name": model.name, "provider": model.provider, "model": model.model}


@router.get("/settings")
def get_settings(request: Request, principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    current = get_shared(db, principal.workspace_id)
    data = settings_data(current)
    data["bound_model"] = bound_model(db, principal.workspace_id)
    return success(request, data, headers={"ETag": settings_tag(current), **REDACT_HEADERS})


@router.patch("/settings")
def edit_settings(payload: SettingsInput, request: Request, principal: Principal = Depends(require_merchant),
                  db: Session = Depends(get_db)):
    current = get_shared(db, principal.workspace_id, lock=True)
    require_etag(request, settings_tag(current), {"current_revision": current.revision}, "settings_version_conflict")
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise ApiError(422, "empty_update", "至少提交一个配置字段")
    if updates.get("default_room_id"):
        authorized_room(db, updates["default_room_id"], principal.workspace_id)
    if updates.get("voice_profile_id"):
        vid = updates["voice_profile_id"]
        pool_voice = db.get(VoicePool, vid)
        if pool_voice is not None:
            assigned = db.scalar(select(WorkspaceVoiceAssignment.id).where(
                WorkspaceVoiceAssignment.workspace_id == principal.workspace_id,
                WorkspaceVoiceAssignment.voice_pool_id == vid))
            if not pool_voice.enabled or assigned is None:
                raise ApiError(422, "voice_unavailable", "当前音色不可用")
        else:
            voice = owned_row(db, VoiceProfile, vid, principal.workspace_id)
            if not voice.enabled:
                raise ApiError(422, "voice_unavailable", "当前音色不可用")
    if updates.get("reply_model_mode") and updates["reply_model_mode"] != current.reply_model_mode:
        current.reply_model_epoch += 1
    for field, value in updates.items():
        setattr(current, field, value)
    current.revision += 1
    current.updated_at = utc_now()
    result, tag = settings_data(current), settings_tag(current)
    result["bound_model"] = bound_model(db, principal.workspace_id)
    db.commit()
    return success(request, result, headers={"ETag": tag, **REDACT_HEADERS})


def faq_data(faq: Faq) -> dict:
    return {"id": faq.id, "room_id": faq.room_id, "question": faq.question, "answer": faq.answer,
            "draft_revision": faq.draft_revision, "published_revision": faq.published_revision,
            "published_at": iso(faq.published_at), "updated_at": iso(faq.updated_at)}


def faq_tag(faq: Faq) -> str:
    revision = f"faq-draft-{faq.draft_revision}-pub-{faq.published_revision or 0}"
    if faq.publication_epoch:
        revision = f"{revision}-epoch-{faq.publication_epoch}"
    return f'"{revision}"'


@router.get("/faq")
def list_faq(request: Request, room_id: str | None = Query(default=None, max_length=36),
             limit: int = Query(default=100, ge=1, le=100), cursor: str | None = Query(default=None, max_length=36),
             principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    query = select(Faq).where(Faq.workspace_id == principal.workspace_id)
    if room_id:
        owned_row(db, Room, room_id, principal.workspace_id)
        query = query.where(Faq.room_id == room_id)
    if cursor:
        query = query.where(Faq.id > cursor)
    rows = list(db.scalars(query.order_by(Faq.id).limit(limit + 1)))
    return success(request, {"items": [faq_data(faq) for faq in rows[:limit]],
                             "next_cursor": rows[limit - 1].id if len(rows) > limit else None})


@router.post("/faq")
def add_faq(payload: FaqInput, request: Request, principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    def mutate():
        authorized_room(db, payload.room_id, principal.workspace_id)
        faq = Faq(workspace_id=principal.workspace_id, **payload.model_dump())
        db.add(faq)
        db.flush()
        return 201, faq_data(faq), {"ETag": faq_tag(faq), **REDACT_HEADERS}

    return idempotent(request, db, principal, "merchant.add_faq", payload.model_dump(), mutate)


@router.get("/faq/{faq_id}")
def get_faq(faq_id: str, request: Request, principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    faq = owned_row(db, Faq, faq_id, principal.workspace_id)
    return success(request, faq_data(faq), headers={"ETag": faq_tag(faq), **REDACT_HEADERS})


@router.patch("/faq/{faq_id}")
def edit_faq(faq_id: str, payload: EditFaqInput, request: Request, principal: Principal = Depends(require_merchant),
             db: Session = Depends(get_db)):
    faq = owned_row(db, Faq, faq_id, principal.workspace_id, lock=True)
    require_etag(request, faq_tag(faq), {"current_revision": faq.draft_revision}, "faq_version_conflict")
    updates = payload.model_dump(exclude_unset=True)
    if not updates or any(value is None for value in updates.values()):
        raise ApiError(422, "invalid_faq_update", "请提交要更新的有效问答字段")
    for field, value in updates.items():
        setattr(faq, field, value)
    faq.draft_revision += 1
    faq.updated_at = utc_now()
    result, tag = faq_data(faq), faq_tag(faq)
    db.commit()
    return success(request, result, headers={"ETag": tag, **REDACT_HEADERS})


@router.post("/faq/{faq_id}/publish")
def publish_faq(faq_id: str, request: Request, principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    def mutate():
        faq = owned_row(db, Faq, faq_id, principal.workspace_id, lock=True)
        require_etag(request, faq_tag(faq), {"current_revision": faq.draft_revision}, "faq_version_conflict")
        authorized_room(db, faq.room_id, principal.workspace_id)
        if faq.published_revision != faq.draft_revision:
            now = utc_now()
            version = db.scalar(select(FaqVersion.id).where(FaqVersion.faq_id == faq.id,
                                                            FaqVersion.revision == faq.draft_revision))
            if version is None:
                db.add(FaqVersion(faq_id=faq.id, revision=faq.draft_revision, workspace_id=faq.workspace_id,
                                  room_id=faq.room_id, question=faq.question, answer=faq.answer, published_at=now))
            db.execute(delete(FaqAudio).where(FaqAudio.faq_id == faq.id))
            faq.published_revision = faq.draft_revision
            faq.published_at = faq.updated_at = now
        return 200, faq_data(faq), {"ETag": faq_tag(faq), **REDACT_HEADERS}

    return idempotent(request, db, principal, f"merchant.publish_faq.{faq_id}",
                      {"if_match": request.headers.get("if-match")}, mutate)


@router.post("/faq/{faq_id}/withdraw")
def withdraw_faq(faq_id: str, request: Request, principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    def mutate():
        faq = owned_row(db, Faq, faq_id, principal.workspace_id, lock=True)
        require_etag(request, faq_tag(faq), {"current_revision": faq.draft_revision}, "faq_version_conflict")
        if faq.published_revision is not None:
            db.execute(delete(FaqAudio).where(FaqAudio.faq_id == faq.id))
            faq.published_revision = None
            faq.published_at = None
            faq.publication_epoch += 1
            faq.updated_at = utc_now()
        return 200, faq_data(faq), {"ETag": faq_tag(faq), **REDACT_HEADERS}

    return idempotent(request, db, principal, f"merchant.withdraw_faq.{faq_id}",
                      {"if_match": request.headers.get("if-match")}, mutate)


def installation_data(install: Installation) -> dict:
    return {"id": install.id, "installation_id": install.installation_id, "label": install.label,
            "workspace_id": install.workspace_id, "created_at": iso(install.created_at)}


def managed_installation_data(install: Installation, usb_ready: bool | None = None,
                              last_online_at: datetime | None = None,
                              include_last_online: bool = False) -> dict:
    status = "offline"
    if install.revoked_at is not None:
        status = "revoked"
    elif usb_ready is not None:
        status = "online"
    result = {"id": install.id, "label": install.label, "created_at": iso(install.created_at),
              "revoked_at": iso(install.revoked_at), "status": status,
              "usb_ready": bool(usb_ready and status == "online")}
    if include_last_online:
        result["last_online_at"] = iso(last_online_at)
    return result


@router.get("/app/installations")
def list_installations(request: Request, limit: int = Query(default=25, ge=1, le=100),
                       cursor: str | None = Query(default=None, max_length=200),
                       principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    now = utc_now()
    include_last_online = request.query_params.get("include_last_online") == "true"
    last_seen = select(func.max(DeviceSignal.seen_at)).where(
        DeviceSignal.device_id == Installation.id,
        DeviceSignal.workspace_id == Installation.workspace_id,
    ).correlate(Installation).scalar_subquery()
    query = select(Installation, DeviceSignal.usb_ready, last_seen).outerjoin(DeviceSignal, and_(
        DeviceSignal.device_id == Installation.id, DeviceSignal.workspace_id == Installation.workspace_id,
        DeviceSignal.is_fresh(now),
    )).where(Installation.workspace_id == principal.workspace_id, Installation.user_id == principal.user_id)
    if cursor:
        created, row_id = unpack_cursor(cursor)
        query = query.where(or_(Installation.created_at < created,
                                and_(Installation.created_at == created, Installation.id < row_id)))
    rows = db.execute(query.order_by(Installation.created_at.desc(), Installation.id.desc()).limit(limit + 1)).all()
    items = [managed_installation_data(install, usb_ready, seen_at, include_last_online)
             for install, usb_ready, seen_at in rows[:limit]]
    marker = pack_cursor(rows[limit - 1][0].created_at, rows[limit - 1][0].id) if len(rows) > limit else None
    return success(request, {"items": items, "next_cursor": marker, "as_of": iso(now)}, headers=REDACT_HEADERS)


@router.post("/app/installations")
def add_installation(payload: InstallationInput, request: Request, principal: Principal = Depends(require_android),
                     db: Session = Depends(get_db)):
    lookup = select(Installation).where(Installation.workspace_id == principal.workspace_id,
                                        Installation.installation_id == payload.installation_id).with_for_update()

    def existing_installation():
        installation = db.scalar(lookup)
        if installation is not None:
            if installation.user_id != principal.user_id:
                raise ApiError(404, "installation_not_found", "未找到安装实例")
            if installation.revoked_at is not None:
                raise ApiError(403, "installation_revoked", "此安装实例已停用")
        return installation

    existing = existing_installation()

    def mutate():
        if existing is not None:
            return 200, installation_data(existing), None
        try:
            with db.begin_nested():
                installation = Installation(workspace_id=principal.workspace_id, user_id=principal.user_id,
                                            installation_id=payload.installation_id, label=payload.label)
                db.add(installation)
                db.flush()
            return 201, installation_data(installation), None
        except IntegrityError:
            installation = existing_installation()
            if installation is None:
                raise
            return 200, installation_data(installation), None

    return idempotent(request, db, principal, "android.add_installation", payload.model_dump(), mutate)


@router.post("/app/installations/{installation_id}/token")
def installation_token(installation_id: str, request: Request, principal: Principal = Depends(require_android),
                       db: Session = Depends(get_db)):
    installation = lock_installation(db, principal, installation_id)
    if installation is None:
        raise ApiError(404, "installation_not_found", "未找到安装实例")
    if installation.revoked_at is not None:
        raise ApiError(403, "installation_revoked", "此安装实例已停用")
    token, seconds = issue_access(request.app.state.settings, principal.user, principal.auth_session, installation)
    return success(request, {"device_token": token, "expires_in": seconds}, headers=REDACT_HEADERS)


@router.post("/app/installations/{installation_id}/revoke")
def revoke_installation(installation_id: str, payload: ReasonInput, request: Request,
                        principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    def mutate():
        installation = lock_installation(db, principal, installation_id)
        if installation is None:
            raise ApiError(404, "installation_not_found", "未找到安装实例")
        now = utc_now()
        if installation.revoked_at is None:
            installation.revoked_at = now
            installation.credential_version += 1
            db.add(AuditEvent(actor_id=principal.user_id, target_id=principal.user_id, workspace_id=principal.workspace_id,
                              action="merchant_revoke_installation", request_id=request.state.request_id, reason=payload.reason,
                              changes={"installation_id": installation.id, "installation_label": installation.label}))
            invalidate_live(request, db, principal.workspace_id, device_id=installation.id, reason="installation_revoked")
        return 200, managed_installation_data(installation), None

    response = idempotent(request, db, principal, f"merchant.revoke_installation.{installation_id}", payload.model_dump(), mutate)
    response.headers.update(REDACT_HEADERS)
    return response


class FallbackInput(Input):
    text: str = Field(max_length=200)
    publish: bool = False


def fallback_data(reply: FallbackReply | None) -> dict:
    if reply is None:
        return {"text": "", "published": False, "revision": 0}
    return {"text": reply.text, "published": reply.published, "revision": reply.revision}


@router.get("/fallback")
def get_fallback(request: Request, principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    reply = db.get(FallbackReply, principal.workspace_id)
    return success(request, fallback_data(reply), headers=REDACT_HEADERS)


@router.put("/fallback")
def put_fallback(payload: FallbackInput, request: Request, principal: Principal = Depends(require_merchant),
                 db: Session = Depends(get_db)):
    reply = db.get(FallbackReply, principal.workspace_id)
    if reply is None:
        reply = FallbackReply(workspace_id=principal.workspace_id, text=payload.text, published=payload.publish)
        db.add(reply)
    else:
        reply.text = payload.text
        reply.published = payload.publish
        reply.revision += 1
        reply.updated_at = utc_now()
    db.commit()
    return success(request, fallback_data(reply), headers=REDACT_HEADERS)
