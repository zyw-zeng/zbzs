import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .contracts import ApiError
from .db import as_utc, get_db, iso, utc_now
from .models import AuthSession, Entitlement, Installation, Membership, User, Workspace


ISSUER = "zbzs-live"
WEB = "live_web"
ANDROID = "live_android"
DEVICE = "live_device"
PASSWORDS = PasswordHasher()
_DUMMY_HASH = PASSWORDS.hash("dummy-password-for-missing-account")


@dataclass(frozen=True)
class Principal:
    user: User
    workspace: Workspace | None
    entitlement: Entitlement | None
    auth_session: AuthSession
    aud: str
    access_expires_at: datetime
    installation_id: str | None = None

    @property
    def user_id(self) -> str:
        return self.user.id

    @property
    def workspace_id(self) -> str | None:
        return self.workspace.id if self.workspace else None

    @property
    def role(self) -> str:
        return self.user.role

    @property
    def session_id(self) -> str:
        return self.auth_session.id

    @property
    def valid_until(self) -> datetime | None:
        return as_utc(self.entitlement.valid_until) if self.entitlement else None

    @property
    def authenticated_until(self) -> datetime:
        return min(self.access_expires_at, as_utc(self.auth_session.expires_at))


def normalize_username(username: str) -> str:
    return unicodedata.normalize("NFKC", username).strip().lower()


def checked_username(value: str) -> str:
    normalized = normalize_username(value)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,63}", normalized):
        raise ApiError(422, "invalid_username", "账号应为 3 至 64 位字母、数字或 ._-，开头须为字母或数字")
    return normalized


def password_matches(password: str, user: User | None) -> bool:
    try:
        verified = PASSWORDS.verify(user.password_hash if user else _DUMMY_HASH, password)
    except (InvalidHashError, VerificationError):
        return False
    return verified and user is not None


def opaque_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def account_state(entitlement: Entitlement | None, *, now: datetime | None = None) -> str:
    if not entitlement:
        return "active"
    if entitlement.disabled_at is not None:
        return "disabled"
    return "active" if as_utc(entitlement.valid_until) > (utc_now() if now is None else now) else "expired"


def get_workspace(db: Session, user: User, bound_workspace: str | None = None):
    if user.role == "platform_admin":
        return None, None
    query = select(Workspace, Entitlement).join(Membership, Membership.workspace_id == Workspace.id).join(
        Entitlement, Entitlement.workspace_id == Workspace.id,
    ).where(Membership.user_id == user.id)
    if bound_workspace is not None:
        query = query.where(Workspace.id == bound_workspace)
    result = db.execute(query.order_by(Workspace.id)).first()
    return (result[0], result[1]) if result else (None, None)


def user_data(user: User, workspace: Workspace | None, entitlement: Entitlement | None, *, now: datetime | None = None) -> dict:
    return {
        "id": user.id, "username": user.username, "role": user.role,
        "workspace_id": workspace.id if workspace else None,
        "workspace_name": workspace.name if workspace else None,
        "status": account_state(entitlement, now=now),
        "valid_until": iso(entitlement.valid_until if entitlement else None),
        "created_at": iso(user.created_at), "last_activity_at": iso(user.last_activity_at),
    }


def issue_access(settings: Settings, user: User, auth_session: AuthSession,
                 install: Installation | None = None) -> tuple[str, int]:
    now = utc_now()
    audience = DEVICE if install else auth_session.audience
    seconds = settings.device_seconds if install else settings.access_seconds
    expires = min(now + timedelta(seconds=seconds), as_utc(auth_session.expires_at))
    if expires <= now:
        raise ApiError(401, "invalid_session", "登录会话已过期或失效")
    claims = {"iss": ISSUER, "sub": user.id, "aud": audience, "sid": auth_session.id,
              "cv": user.credential_version, "iat": now, "exp": expires}
    if install:
        claims.update(did=install.id, dv=install.credential_version)
    return jwt.encode(claims, settings.signing_key, algorithm="HS256"), int((expires - now).total_seconds())


def bearer_token(value: str | None) -> str:
    pieces = (value or "").split()
    if len(pieces) != 2 or pieces[0].lower() != "bearer" or len(pieces[1]) > 4096:
        raise ApiError(401, "authentication_required", "请登录后重试")
    return pieces[1]


def authenticate_token(db: Session, token: str, settings: Settings) -> Principal:
    invalid = ApiError(401, "invalid_session", "登录会话已过期或失效")
    try:
        claims = jwt.decode(token, settings.signing_key, algorithms=["HS256"], issuer=ISSUER,
                            options={"verify_aud": False, "require": ["exp", "sub", "sid", "aud", "cv"]})
        access_expires_at = datetime.fromtimestamp(int(claims["exp"]), UTC)
    except (jwt.InvalidTokenError, TypeError, ValueError, OverflowError, OSError) as exc:
        raise invalid from exc
    audience = claims["aud"]
    if audience not in (WEB, ANDROID, DEVICE) or not isinstance(claims["sid"], str):
        raise invalid
    auth_session = db.get(AuthSession, claims["sid"])
    if (auth_session is None or auth_session.revoked_at is not None
            or auth_session.user_id != claims["sub"]
            or auth_session.audience != (ANDROID if audience == DEVICE else audience)
            or as_utc(auth_session.expires_at) <= utc_now()):
        raise invalid
    user = db.get(User, auth_session.user_id)
    if user is None or auth_session.credential_version != user.credential_version or claims["cv"] != user.credential_version:
        raise invalid
    workspace, entitlement = get_workspace(db, user, auth_session.workspace_id)
    if user.role != "platform_admin" and (workspace is None or account_state(entitlement) != "active"):
        raise invalid
    install_id = None
    if audience == DEVICE:
        if not isinstance(claims.get("did"), str):
            raise invalid
        install = db.get(Installation, claims["did"])
        if (install is None or install.revoked_at is not None or workspace is None
                or install.workspace_id != workspace.id or install.user_id != user.id
                or install.credential_version != claims.get("dv")):
            raise invalid
        install_id = install.id
    return Principal(user, workspace, entitlement, auth_session, audience, access_expires_at, install_id)


def get_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    return authenticate_token(db, bearer_token(request.headers.get("authorization")), request.app.state.settings)


def require_admin(principal: Principal = Depends(get_principal)) -> Principal:
    if principal.aud != WEB:
        raise ApiError(401, "invalid_audience", "请使用管理网页会话")
    if principal.role != "platform_admin":
        raise ApiError(403, "permission_denied", "需要平台管理员权限")
    return principal


def require_merchant(principal: Principal = Depends(get_principal)) -> Principal:
    if principal.aud not in (WEB, ANDROID):
        raise ApiError(401, "invalid_audience", "请使用商户用户会话")
    if principal.role != "merchant" or principal.workspace_id is None:
        raise ApiError(403, "permission_denied", "需要商户权限")
    return principal


def require_android(principal: Principal = Depends(require_merchant)) -> Principal:
    if principal.aud != ANDROID:
        raise ApiError(401, "invalid_audience", "请使用 Android 商户会话")
    return principal


def require_device(principal: Principal = Depends(get_principal)) -> Principal:
    if principal.aud != DEVICE:
        raise ApiError(401, "invalid_audience", "需要独立设备会话")
    return principal
