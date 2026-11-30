import base64
import binascii
import json
from datetime import date, datetime, time, timedelta
from secrets import token_urlsafe
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .contracts import ApiError, success
from .db import as_utc, get_db, iso, utc_now
from .models import AuditEvent, AuthSession, Entitlement, Membership, RoomGrant, User, VoiceProfile, Workspace, WorkspaceSettings
from .mutations import idempotent, invalidate_live
from .runtime_contracts import PASSWORD_CHANGED
from .security import (ANDROID, DEVICE, PASSWORDS, WEB, Principal, account_state, checked_username, get_principal,
                       get_workspace, issue_access, normalize_username, opaque_digest, password_matches, require_admin,
                       require_merchant, user_data)


router = APIRouter()
SHANGHAI = ZoneInfo("Asia/Shanghai")
REDACT_HEADERS = {"Cache-Control": "no-store"}
DUE_SOON_CURSOR_PREFIX = "renewal."


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class LoginInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=300)
    client: Literal["web", "android"]


class RefreshInput(Input):
    refresh_token: str = Field(min_length=20, max_length=200)


class ChangePasswordInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: SecretStr = Field(min_length=1, max_length=300)
    new_password: SecretStr = Field(min_length=12, max_length=300)

    @field_validator("new_password")
    @classmethod
    def nonblank_password(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("提供非空白的新密码")
        return value


class CreateUserInput(Input):
    username: str = Field(min_length=3, max_length=64)
    workspace_name: str = Field(min_length=1, max_length=100)
    valid_until: date


class ValidityInput(Input):
    valid_until: date
    expected_qualification_version: int | None = Field(default=None, ge=1, strict=True)
    expected_workspace_id: str | None = Field(default=None, min_length=1, max_length=36)


class ReasonInput(Input):
    reason: str = Field(min_length=1, max_length=400)


def expiry_cutoff(day: date) -> datetime:
    try:
        return as_utc(datetime.combine(day + timedelta(days=1), time.min, tzinfo=SHANGHAI))
    except (OverflowError, ValueError) as exc:
        raise ApiError(422, "invalid_valid_until", "有效期日期超出范围") from exc


def due_soon_filter(now: datetime):
    cutoff = expiry_cutoff(now.astimezone(SHANGHAI).date() + timedelta(days=14))
    return and_(Entitlement.disabled_at.is_(None), Entitlement.valid_until > now, Entitlement.valid_until <= cutoff)


def service_cutoff(day: date, *, now: datetime | None = None) -> datetime:
    cutoff = expiry_cutoff(day)
    if cutoff <= (utc_now() if now is None else now):
        raise ApiError(422, "invalid_valid_until", "有效期不能早于今天")
    return cutoff


def login_result(request: Request, user: User, session: AuthSession, refresh: str,
                 workspace: Workspace | None, entitlement: Entitlement | None):
    access, seconds = issue_access(request.app.state.settings, user, session)
    return {"access_token": access, "refresh_token": refresh, "expires_in": seconds,
            "user": user_data(user, workspace, entitlement)}


@router.post("/auth/login")
def login(payload: LoginInput, request: Request, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.username == normalize_username(payload.username)).with_for_update())
    if not password_matches(payload.password, user):
        raise ApiError(401, "invalid_credentials", "账号或密码不正确")
    if payload.client == "android" and user.role != "merchant":
        raise ApiError(403, "permission_denied", "Android 仅支持商户账号")
    workspace, entitlement = get_workspace(db, user)
    if user.role == "merchant" and (workspace is None or account_state(entitlement) != "active"):
        raise ApiError(403, "account_unavailable", "商户账号已停用或有效期已结束")
    if PASSWORDS.check_needs_rehash(user.password_hash):
        user.password_hash = PASSWORDS.hash(payload.password)
    now = utc_now()
    settings = request.app.state.settings
    refresh = token_urlsafe(32)
    refresh_deadline = now + timedelta(seconds=settings.refresh_seconds)
    expires_at = min(refresh_deadline, as_utc(entitlement.valid_until)) if entitlement else refresh_deadline
    session = AuthSession(user_id=user.id, workspace_id=workspace.id if workspace else None,
                          audience=WEB if payload.client == "web" else ANDROID,
                          credential_version=user.credential_version, refresh_digest=opaque_digest(refresh),
                          expires_at=expires_at, refresh_deadline_at=refresh_deadline)
    user.last_activity_at = now
    db.add(session)
    db.flush()
    result = login_result(request, user, session, refresh, workspace, entitlement)
    db.commit()
    return success(request, result, headers=REDACT_HEADERS)


@router.post("/auth/refresh")
def refresh_login(payload: RefreshInput, request: Request, db: Session = Depends(get_db)):
    digest = opaque_digest(payload.refresh_token)
    candidate = db.execute(select(AuthSession.id, AuthSession.user_id).where(AuthSession.refresh_digest == digest)).one_or_none()
    if candidate is None:
        raise ApiError(401, "invalid_refresh_token", "刷新凭据已失效")
    user = db.scalar(select(User).where(User.id == candidate.user_id).with_for_update())
    session = db.scalar(select(AuthSession).where(AuthSession.id == candidate.id).with_for_update())
    if (user is None or session is None or session.refresh_digest != digest or session.revoked_at is not None
            or as_utc(session.expires_at) <= utc_now() or session.credential_version != user.credential_version):
        raise ApiError(401, "invalid_refresh_token", "刷新凭据已失效")
    workspace, entitlement = get_workspace(db, user, session.workspace_id)
    if user.role == "merchant" and (workspace is None or account_state(entitlement) != "active"):
        raise ApiError(401, "invalid_refresh_token", "刷新凭据已失效")
    refresh = token_urlsafe(32)
    session.refresh_digest = opaque_digest(refresh)
    result = login_result(request, user, session, refresh, workspace, entitlement)
    db.commit()
    return success(request, result, headers=REDACT_HEADERS)


@router.post("/auth/change-password")
def change_password(payload: ChangePasswordInput, request: Request, principal: Principal = Depends(require_merchant),
                    db: Session = Depends(get_db)):
    db.scalar(select(User.id).where(User.id == principal.user_id).with_for_update())
    # A concurrent reset, logout, or password change may have revoked the dependency's token while waiting.
    db.expire_all()
    principal = require_merchant(get_principal(request, db))
    current_password = payload.current_password.get_secret_value()
    new_password = payload.new_password.get_secret_value()
    user = principal.user
    if not password_matches(current_password, user):
        raise ApiError(422, "current_password_incorrect", "当前密码不正确。")
    if new_password == current_password:
        raise ApiError(422, "password_unchanged", "新密码应与当前密码不同。")

    workspace_ids = set(db.scalars(select(AuthSession.workspace_id).where(
        AuthSession.user_id == user.id, AuthSession.workspace_id.is_not(None),
    ).distinct()))
    workspace_ids.add(principal.workspace_id)
    user.password_hash = PASSWORDS.hash(new_password)
    user.credential_version += 1
    db.execute(update(AuthSession).where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
               .values(revoked_at=utc_now()))
    for workspace_id in sorted(workspace_ids):
        invalidate_live(request, db, workspace_id, user_id=user.id, reason=PASSWORD_CHANGED)
    audit(request, db, principal, user, principal.workspace, PASSWORD_CHANGED, {})
    db.commit()
    return success(request, {"password_changed": True}, headers={"Cache-Control": "private, no-store"})


@router.post("/auth/logout")
def logout(request: Request, principal: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if principal.aud == DEVICE:
        raise ApiError(401, "invalid_audience", "此接口需要用户会话")
    # Lock user first, consistent with password reset and refresh.
    db.scalar(select(User.id).where(User.id == principal.user_id).with_for_update())
    db.execute(update(AuthSession).where(AuthSession.id == principal.session_id,
                                         AuthSession.revoked_at.is_(None)).values(revoked_at=utc_now()))
    if principal.aud == ANDROID:
        invalidate_live(request, db, principal.workspace_id, user_id=principal.user_id,
                        auth_session_id=principal.session_id, reason="android_logout")
    db.commit()
    return success(request, {"logged_out": True})


@router.get("/me")
def me(request: Request, principal: Principal = Depends(get_principal)):
    if principal.aud == DEVICE:
        raise ApiError(401, "invalid_audience", "此接口需要用户会话")
    result = user_data(principal.user, principal.workspace, principal.entitlement)
    result["capabilities"] = (
        ["admin:users", "admin:analytics", "admin:operations"] if principal.role == "platform_admin" else
        ["merchant:settings", "merchant:reports"] + (["app:operate", "app:install"] if principal.aud == ANDROID else [])
    )
    return success(request, result)


def merchant(db: Session, target_id: str, *, lock: bool = False):
    query = select(User).where(User.id == target_id, User.role == "merchant")
    user = db.scalar(query.with_for_update() if lock else query)
    if user is None:
        raise ApiError(404, "user_not_found", "未找到直播商户账号")
    workspace, entitlement = get_workspace(db, user)
    if workspace is None:
        raise ApiError(404, "user_not_found", "未找到直播商户工作区")
    if lock:
        db.refresh(entitlement, with_for_update=True)
    return user, workspace, entitlement


def qualification_data(user: User, workspace: Workspace, entitlement: Entitlement, *, now: datetime | None = None) -> dict:
    return {**user_data(user, workspace, entitlement, now=now), "qualification_version": entitlement.version}


def canonical_entitled_workspaces(user_id: str | None = None):
    # Match get_workspace when an account has historical memberships.
    scopes = select(Membership.user_id, func.min(Membership.workspace_id).label("workspace_id")).join(
        Entitlement, Entitlement.workspace_id == Membership.workspace_id,
    ).group_by(Membership.user_id)
    if user_id is not None:
        scopes = scopes.where(Membership.user_id == user_id)
    return scopes.subquery()


def audit(request: Request, db: Session, actor: Principal, user: User, workspace: Workspace,
          action: str, changes: dict, reason: str | None = None):
    db.add(AuditEvent(actor_id=actor.user_id, target_id=user.id, workspace_id=workspace.id, action=action,
                      changes=changes, reason=reason, request_id=request.state.request_id))


def pack_cursor(timestamp: datetime, row_id: str) -> str:
    payload = json.dumps([iso(timestamp), row_id]).encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def unpack_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        timestamp, row_id = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if not isinstance(row_id, str) or len(row_id) > 36:
            raise ValueError
        return as_utc(datetime.fromisoformat(timestamp)), row_id
    except (ValueError, TypeError, UnicodeError, binascii.Error) as exc:
        raise ApiError(422, "invalid_cursor", "分页游标无效") from exc


@router.get("/admin/users")
def list_users(request: Request, q: str = Query(default="", max_length=100),
               status: Literal["active", "expired", "disabled", "due_soon"] | None = None,
               expiry_from: date | None = None, expiry_to: date | None = None,
               user_id: str | None = Query(default=None, min_length=1, max_length=36),
               limit: int = Query(default=40, ge=1, le=100), cursor: str | None = Query(default=None, max_length=200),
               _admin: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    now = utc_now()
    scope = canonical_entitled_workspaces(user_id)
    query = select(User, Workspace, Entitlement).join(scope, scope.c.user_id == User.id).join(
        Workspace, Workspace.id == scope.c.workspace_id,
    ).join(Entitlement, Entitlement.workspace_id == Workspace.id).where(User.role == "merchant")
    if q.strip():
        keyword = q.strip().lower()
        query = query.where(or_(User.username.contains(keyword, autoescape=True),
                                func.lower(Workspace.name).contains(keyword, autoescape=True)))
    due_soon = status == "due_soon"
    if due_soon:
        query = query.where(due_soon_filter(now))
    elif status == "disabled":
        query = query.where(Entitlement.disabled_at.is_not(None))
    elif status:
        query = query.where(Entitlement.disabled_at.is_(None),
                            Entitlement.valid_until > now if status == "active" else Entitlement.valid_until <= now)
    if expiry_from and expiry_to and expiry_from > expiry_to:
        raise ApiError(422, "invalid_expiry_range", "有效期筛选范围无效")
    if expiry_from:
        query = query.where(Entitlement.valid_until >= expiry_cutoff(expiry_from))
    if expiry_to:
        query = query.where(Entitlement.valid_until <= expiry_cutoff(expiry_to))
    if cursor and (due_soon != cursor.startswith(DUE_SOON_CURSOR_PREFIX)):
        raise ApiError(422, "invalid_cursor", "分页游标不适用于当前状态筛选")
    if due_soon:
        if cursor:
            expiry, row_id = unpack_cursor(cursor[len(DUE_SOON_CURSOR_PREFIX):])
            query = query.where(or_(Entitlement.valid_until > expiry,
                                    and_(Entitlement.valid_until == expiry, User.id > row_id)))
        query = query.order_by(Entitlement.valid_until, User.id)
    else:
        if cursor:
            created, row_id = unpack_cursor(cursor)
            query = query.where(or_(User.created_at < created, and_(User.created_at == created, User.id < row_id)))
        query = query.order_by(User.created_at.desc(), User.id.desc())
    rows = db.execute(query.limit(limit + 1)).all()
    marker = None
    if len(rows) > limit:
        user, _, entitlement = rows[limit - 1]
        marker = (DUE_SOON_CURSOR_PREFIX + pack_cursor(entitlement.valid_until, user.id)
                  if due_soon else pack_cursor(user.created_at, user.id))
    return success(request, {"items": [user_data(*row, now=now) for row in rows[:limit]], "next_cursor": marker})


@router.post("/admin/users")
def create_user(payload: CreateUserInput, request: Request, admin: Principal = Depends(require_admin),
                db: Session = Depends(get_db)):
    username = checked_username(payload.username)
    body = {**payload.model_dump(mode="json"), "username": username}

    def mutate():
        cutoff = service_cutoff(payload.valid_until)
        password = token_urlsafe(18)
        user = User(username=username, password_hash=PASSWORDS.hash(password), role="merchant")
        workspace = Workspace(name=payload.workspace_name)
        try:
            with db.begin_nested():
                db.add_all([user, workspace])
                db.flush()
        except IntegrityError as exc:
            raise ApiError(409, "username_taken", "此账号已存在") from exc
        entitlement = Entitlement(workspace_id=workspace.id, valid_until=cutoff)
        db.add_all([Membership(workspace_id=workspace.id, user_id=user.id), entitlement])
        shared = WorkspaceSettings(workspace_id=workspace.id)
        settings = request.app.state.settings
        if settings.dev_mode and settings.demo_grants:
            voice = VoiceProfile(workspace_id=workspace.id, label="标准女声", provider_voice_id="female-shaonv")
            db.add(voice)
            db.flush()
            shared.voice_profile_id = voice.id
            db.add(RoomGrant(workspace_id=workspace.id, room_key=settings.demo_room_key, allow_playback=True))
        db.add(shared)
        audit(request, db, admin, user, workspace, "create_user", {"valid_until": iso(cutoff)})
        return 201, {**user_data(user, workspace, entitlement), "initial_password": password}, REDACT_HEADERS

    return idempotent(request, db, admin, "admin.create_user", body, mutate, secret=True)


@router.get("/admin/users/{user_id}")
def get_user(user_id: str, request: Request, _admin: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    return success(request, qualification_data(*merchant(db, user_id)))


@router.get("/admin/users/{user_id}/settings")
def get_user_settings(user_id: str, request: Request, _admin: Principal = Depends(require_admin),
                      db: Session = Depends(get_db)):
    _, workspace, _ = merchant(db, user_id)
    settings = db.scalar(select(WorkspaceSettings).where(WorkspaceSettings.workspace_id == workspace.id))
    if settings is None:
        raise ApiError(404, "settings_not_found", "未找到工作区配置")
    result = {
        "default_room_id": settings.default_room_id,
        "voice_profile_id": settings.voice_profile_id,
        "reply_model_mode": settings.reply_model_mode,
        "agent_provider": settings.agent_provider,
        "agent_app_id": settings.agent_app_id,
        "agent_fallback_mode": settings.agent_fallback_mode,
        "revision": settings.revision,
        "updated_at": iso(settings.updated_at),
    }
    return success(request, result, headers={"ETag": f'"live-settings-{settings.revision}"', **REDACT_HEADERS})


@router.patch("/admin/users/{user_id}")
def edit_user(user_id: str, payload: ValidityInput, request: Request, admin: Principal = Depends(require_admin),
              db: Session = Depends(get_db)):
    user, workspace, entitlement = merchant(db, user_id, lock=True)
    now = utc_now()
    if (payload.expected_qualification_version not in (None, entitlement.version)
            or payload.expected_workspace_id not in (None, workspace.id)):
        raise ApiError(412, "qualification_version_conflict", "商户资格已更新，请核对当前有效期",
                       {"current": qualification_data(user, workspace, entitlement, now=now)})
    previous = as_utc(entitlement.valid_until)
    cutoff = service_cutoff(payload.valid_until, now=now)
    entitlement.valid_until = cutoff
    if cutoff != previous:
        entitlement.version += 1
    sessions = update(AuthSession).where(
        AuthSession.workspace_id == workspace.id, AuthSession.revoked_at.is_(None),
    )
    if cutoff < previous or previous <= now:
        session_cutoff = min(previous, cutoff)
        db.execute(sessions.where(AuthSession.expires_at > session_cutoff).values(expires_at=session_cutoff))
    elif cutoff > previous and entitlement.disabled_at is None:
        # Only extend sessions that are still active and capped by the old entitlement.
        deadline = AuthSession.refresh_deadline_at
        db.execute(sessions.where(
            AuthSession.user_id == user.id, AuthSession.credential_version == user.credential_version,
            AuthSession.expires_at == previous, deadline > previous,
        ).values(expires_at=case((deadline < cutoff, deadline), else_=cutoff)))
    if cutoff < previous:
        invalidate_live(request, db, workspace.id, user_id=user.id, reason="entitlement_shortened", valid_until=cutoff)
    audit(request, db, admin, user, workspace, "change_validity", {"before": iso(previous), "after": iso(cutoff)})
    result = qualification_data(user, workspace, entitlement, now=now)
    db.commit()
    return success(request, result)


@router.post("/admin/users/{user_id}/{action}")
def change_account(user_id: str, action: Literal["disable", "reactivate", "reset-password"], payload: ReasonInput,
                   request: Request, admin: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    def mutate():
        user, workspace, entitlement = merchant(db, user_id, lock=True)
        prior = account_state(entitlement)
        now = utc_now()
        result = {}
        if action == "reactivate":
            if as_utc(entitlement.valid_until) <= now:
                raise ApiError(409, "entitlement_expired", "请先调整有效期")
            if entitlement.disabled_at is not None:
                entitlement.disabled_at = None
                entitlement.version += 1
        elif action == "reset-password" or entitlement.disabled_at is None:
            if action == "disable":
                entitlement.disabled_at = now
                entitlement.version += 1
            else:
                result["initial_password"] = token_urlsafe(18)
                user.password_hash = PASSWORDS.hash(result["initial_password"])
                user.credential_version += 1
            db.execute(update(AuthSession).where(AuthSession.user_id == user.id,
                                                 AuthSession.revoked_at.is_(None)).values(revoked_at=now))
            invalidate_live(request, db, workspace.id, user_id=user.id, reason=action)
        result.update(qualification_data(user, workspace, entitlement))
        audit(request, db, admin, user, workspace, action, {"before": prior, "after": result["status"]}, payload.reason)
        return 200, result, REDACT_HEADERS if action == "reset-password" else None

    return idempotent(request, db, admin, f"admin.{action}.{user_id}", {"reason": payload.reason}, mutate,
                      secret=action == "reset-password")


@router.get("/admin/users/{user_id}/audit")
def list_audit(user_id: str, request: Request, limit: int = Query(default=40, ge=1, le=100),
               cursor: str | None = Query(default=None, max_length=200),
               _admin: Principal = Depends(require_admin), db: Session = Depends(get_db)):
    merchant(db, user_id)
    query = select(AuditEvent, User.username).join(User, User.id == AuditEvent.actor_id).where(AuditEvent.target_id == user_id)
    if cursor:
        created, row_id = unpack_cursor(cursor)
        query = query.where(or_(AuditEvent.created_at < created, and_(AuditEvent.created_at == created, AuditEvent.id < row_id)))
    rows = list(db.execute(query.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(limit + 1)))
    marker = pack_cursor(rows[limit - 1][0].created_at, rows[limit - 1][0].id) if len(rows) > limit else None
    result = [{"id": event.id, "actor": actor, "action": event.action, "reason": event.reason,
               "changes": event.changes, "created_at": iso(event.created_at), "request_id": event.request_id}
              for event, actor in rows[:limit]]
    return success(request, {"items": result, "next_cursor": marker})


def bootstrap_admin(db: Session, username: str, password: str) -> None:
    if not username:
        return
    normalized = checked_username(username)
    current = db.scalar(select(User).where(User.username == normalized))
    if current is None:
        db.add(User(username=normalized, password_hash=PASSWORDS.hash(password), role="platform_admin"))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            current = db.scalar(select(User).where(User.username == normalized))
            if current is None:
                raise
    if current is not None and current.role != "platform_admin":
        raise RuntimeError("Bootstrap admin username is already a merchant account")
