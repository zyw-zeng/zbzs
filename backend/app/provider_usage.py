"""Authorize workspace-scoped paid provider attempts and manage their daily limits."""

from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import BigInteger, CheckConstraint, Date, ForeignKey, String, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .accounts import SHANGHAI, Input, audit, merchant
from .contracts import ApiError, success
from .db import Base, as_utc, get_db, get_read_snapshot, iso, utc_now
from .models import Workspace
from .runtime_models import CommentEvent, LiveSession
from .mutations import idempotent, require_etag
from .room_grants import lock_audited_workspace
from .security import Principal, get_principal, require_admin, require_merchant


PROVIDERS = ("minimax", "deepseek")
MAX_PROVIDER_LIMIT = 2147483647
PRIVATE = {"Cache-Control": "private, no-store"}
Provider = Literal["minimax", "deepseek"]
Reservation = Literal["accepted", "exhausted", "expired"]
Admin = Annotated[Principal, Depends(require_admin)]
ReadDb = Annotated[Session, Depends(get_read_snapshot)]
WriteDb = Annotated[Session, Depends(get_db)]
router = APIRouter()


class WorkspaceProviderLimits(Base):
    __tablename__ = "workspace_provider_limits"
    __table_args__ = (
        CheckConstraint(f"minimax_limit BETWEEN 0 AND {MAX_PROVIDER_LIMIT}", name="ck_provider_limits_minimax"),
        CheckConstraint(f"deepseek_limit BETWEEN 0 AND {MAX_PROVIDER_LIMIT}", name="ck_provider_limits_deepseek"),
        CheckConstraint("revision >= 1", name="ck_provider_limits_revision"),
    )

    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    minimax_limit: Mapped[int | None]
    deepseek_limit: Mapped[int | None]
    revision: Mapped[int] = mapped_column(default=1, server_default="1")


class WorkspaceProviderUsage(Base):
    __tablename__ = "workspace_provider_usage"
    __table_args__ = (
        CheckConstraint("provider IN ('minimax', 'deepseek')", name="ck_provider_usage_provider"),
        CheckConstraint("used >= 1", name="ck_provider_usage_used"),
    )

    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    provider: Mapped[str] = mapped_column(String(12), primary_key=True)
    business_day: Mapped[date] = mapped_column(Date, primary_key=True)
    used: Mapped[int] = mapped_column(BigInteger)


class LimitsInput(Input):
    minimax_limit: int | None = Field(strict=True, ge=0, le=MAX_PROVIDER_LIMIT)
    deepseek_limit: int | None = Field(strict=True, ge=0, le=MAX_PROVIDER_LIMIT)


def lock_provider_workspace(db: Session, workspace_id: str) -> bool:
    """Serialize with other attempts and administrator limit writes inside the current transaction."""
    return db.scalar(select(Workspace.id).where(Workspace.id == workspace_id)
                     .with_for_update(key_share=True)) is not None


def reserve_provider_call(db: Session, workspace_id: str, provider: Provider, *,
                          deadline: datetime | None = None) -> Reservation:
    """Reserve one attempt in a writer transaction. Commit before the provider call."""
    if provider not in PROVIDERS:
        raise ValueError("Unknown provider")
    if not lock_provider_workspace(db, workspace_id):
        return "expired"
    now = utc_now()
    if deadline is not None and as_utc(deadline) <= now:
        return "expired"
    limits = db.get(WorkspaceProviderLimits, workspace_id, populate_existing=True)
    limit = getattr(limits, f"{provider}_limit") if limits is not None else None
    if limit == 0:
        return "exhausted"
    day = now.astimezone(SHANGHAI).date()
    current = db.get(WorkspaceProviderUsage, (workspace_id, provider, day), populate_existing=True)
    if current is None:
        db.add(WorkspaceProviderUsage(workspace_id=workspace_id, provider=provider, business_day=day, used=1))
    elif limit is None or current.used < limit:
        current.used += 1
    else:
        return "exhausted"
    return "accepted"


def usage_view(db: Session, workspace_id: str, now: datetime) -> dict:
    day = now.astimezone(SHANGHAI).date()
    limits = db.get(WorkspaceProviderLimits, workspace_id)
    counts = dict(db.execute(select(WorkspaceProviderUsage.provider, WorkspaceProviderUsage.used).where(
        WorkspaceProviderUsage.workspace_id == workspace_id, WorkspaceProviderUsage.business_day == day,
    )).all())
    day_start = datetime.combine(day, time.min, SHANGHAI)
    day_end = datetime.combine(day + timedelta(days=1), time.min, SHANGHAI)
    comment_count = db.scalar(select(func.count()).select_from(CommentEvent).join(
        LiveSession, LiveSession.id == CommentEvent.session_id,
    ).where(LiveSession.workspace_id == workspace_id,
            CommentEvent.received_at >= day_start, CommentEvent.received_at < day_end)) or 0
    return {"workspace_id": workspace_id, "business_day": day.isoformat(), "as_of": iso(now),
            "reset_at": iso(datetime.combine(day + timedelta(days=1), time.min, SHANGHAI)),
            "comment_count": comment_count,
            **{provider: {"used": counts.get(provider, 0),
                          "limit": getattr(limits, f"{provider}_limit") if limits else None} for provider in PROVIDERS},
            "revision": limits.revision if limits else 1}


def usage_etag(view: dict) -> str:
    return f'"provider-limits-{view["workspace_id"]}-{view["revision"]}"'


def target_merchant(db: Session, user_id: str):
    if "\0" in user_id:
        raise ApiError(404, "user_not_found", "未找到直播商户账号")
    return merchant(db, user_id)


@router.get("/provider-usage")
def merchant_usage(request: Request, db: ReadDb):
    actor = require_merchant(get_principal(request, db))
    return success(request, usage_view(db, actor.workspace_id, utc_now()), headers=PRIVATE)


@router.get("/admin/users/{user_id}/provider-usage")
def admin_usage(user_id: str, request: Request, db: ReadDb):
    require_admin(get_principal(request, db))
    _, workspace, _ = target_merchant(db, user_id)
    view = usage_view(db, workspace.id, utc_now())
    return success(request, view, headers={**PRIVATE, "ETag": usage_etag(view)})


@router.patch("/admin/users/{user_id}/provider-usage")
def set_provider_limits(user_id: str, payload: LimitsInput, request: Request, db: WriteDb, admin: Admin):
    user, workspace, _ = target_merchant(db, user_id)
    if_match = request.headers.get("If-Match", "").strip()
    if not if_match:
        raise ApiError(428, "if_match_required", "请先读取当前版本，再附上 If-Match 保存")
    values = payload.model_dump()

    def mutate():
        if not lock_audited_workspace(db, workspace.id, admin.user_id, user.id, no_key_update=True):
            raise ApiError(404, "user_not_found", "未找到直播商户工作区")
        now = utc_now()
        current = usage_view(db, workspace.id, now)
        require_etag(request, usage_etag(current), {"current": current}, "provider_limits_version_conflict")
        previous = {f"{provider}_limit": current[provider]["limit"] for provider in PROVIDERS}
        if previous == values:
            return 200, current, {**PRIVATE, "ETag": usage_etag(current)}

        limits = db.get(WorkspaceProviderLimits, workspace.id)
        if limits is None:
            limits = WorkspaceProviderLimits(workspace_id=workspace.id)
            db.add(limits)
        limits.minimax_limit, limits.deepseek_limit = payload.minimax_limit, payload.deepseek_limit
        limits.revision = current["revision"] + 1
        audit(request, db, admin, user, workspace, "provider_limits_changed", {
            "previous": previous, "current": values, "revision": limits.revision,
        })
        db.flush()
        updated = usage_view(db, workspace.id, now)
        return 200, updated, {**PRIVATE, "ETag": usage_etag(updated)}

    response = idempotent(request, db, admin, f"admin.provider_limits:{workspace.id}",
                          {**values, "if_match": if_match}, mutate, secret=True)
    response.headers.update(PRIVATE)
    return response
