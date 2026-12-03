from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field, StrictBool
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .accounts import Input, audit, merchant
from .contracts import ApiError, success
from .db import get_db, utc_now
from .models import VoiceProfile, WorkspaceSettings
from .mutations import idempotent, require_etag
from .provision import record_voice_profile
from .room_grants import lock_audited_workspace
from .runtime import pause_for_disabled_voice
from .security import Principal, require_admin
from .voice_preview import VoicePreview


router = APIRouter(prefix="/admin/users/{user_id}/voice-profiles")
Admin = Annotated[Principal, Depends(require_admin)]
Db = Annotated[Session, Depends(get_db)]
PRIVATE_HEADERS = {"Cache-Control": "private, no-store"}


class ApprovedVoiceInput(Input):
    provider_voice_id: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=100)
    provider: Literal["minimax", "aliyun_cosyvoice", "qwen_tts"] = "minimax"
    model: str | None = Field(default=None, max_length=80)


class VoiceAvailabilityInput(Input):
    enabled: StrictBool
    reason: str = Field(min_length=1, max_length=250)


def voice_data(voice: VoiceProfile, default_id: str | None) -> dict:
    return {"id": voice.id, "provider_voice_id": voice.provider_voice_id, "label": voice.label,
            "provider": voice.provider, "model": voice.model,
            "enabled": voice.enabled, "is_default": voice.id == default_id,
            "etag": f'"voice-profile-{voice.id}-{voice.availability_revision}"'}


@router.get("")
def list_voice_profiles(user_id: str, request: Request, db: Db, _admin: Admin,
                        cursor: str | None = Query(None, min_length=1, max_length=36),
                        limit: int = Query(30, ge=1, le=100)):
    _, workspace, _ = merchant(db, user_id)
    query = select(VoiceProfile, WorkspaceSettings.voice_profile_id).outerjoin(
        WorkspaceSettings, WorkspaceSettings.workspace_id == VoiceProfile.workspace_id,
    ).where(VoiceProfile.workspace_id == workspace.id)
    if cursor is not None:
        query = query.where(VoiceProfile.id > cursor)
    rows = db.execute(query.order_by(VoiceProfile.id).limit(limit + 1)).all()
    result = {"items": [voice_data(voice, default_id) for voice, default_id in rows[:limit]],
              "next_cursor": rows[limit - 1][0].id if len(rows) > limit else None}
    return success(request, result, headers=PRIVATE_HEADERS)


@router.post("")
def create_voice_profile(user_id: str, payload: ApprovedVoiceInput, request: Request, db: Db, admin: Admin):
    user, workspace, _ = merchant(db, user_id)

    def mutate():
        if not lock_audited_workspace(db, workspace.id, admin.user_id, user.id):
            raise ApiError(404, "user_not_found", "未找到直播商户工作区")
        voice, changes = record_voice_profile(db, workspace.id, payload.provider_voice_id, payload.label,
                                              provider=payload.provider, model=payload.model)
        audit(request, db, admin, user, workspace, "operator_provision_voice", changes)
        return 201, voice_data(voice, None), PRIVATE_HEADERS

    response = idempotent(request, db, admin, f"admin.create_voice_profile:{workspace.id}",
                          payload.model_dump(mode="json"), mutate, secret=True)
    response.headers.update(PRIVATE_HEADERS)
    return response


@router.patch("/{voice_id}")
def change_voice_availability(user_id: str, voice_id: str, payload: VoiceAvailabilityInput,
                              request: Request, db: Db, admin: Admin):
    user, workspace, _ = merchant(db, user_id)
    if_match = request.headers.get("If-Match", "").strip()
    if not if_match:
        raise ApiError(428, "if_match_required", "请先读取当前版本，再附上 If-Match 保存")

    def mutate():
        if not lock_audited_workspace(db, workspace.id, admin.user_id, user.id, no_key_update=True):
            raise ApiError(404, "user_not_found", "未找到直播商户工作区")
        settings = db.get(WorkspaceSettings, workspace.id, with_for_update=True)
        default_id = settings.voice_profile_id if settings else None
        voice = db.scalar(select(VoiceProfile).where(
            VoiceProfile.id == voice_id, VoiceProfile.workspace_id == workspace.id,
        ).with_for_update())
        if voice is None:
            raise ApiError(404, "voice_profile_not_found", "未找到该商户的音色。")
        current = voice_data(voice, default_id)
        require_etag(request, current["etag"], {"current": current}, "voice_profile_version_conflict")
        if voice.enabled == payload.enabled:
            return 200, current, PRIVATE_HEADERS

        was_default = bool(default_id == voice.id and not payload.enabled)
        voice.enabled = payload.enabled
        voice.availability_revision += 1
        if was_default:
            settings.voice_profile_id = default_id = None
            settings.revision += 1
            settings.updated_at = utc_now()
        if not voice.enabled:
            pause_for_disabled_voice(db, workspace.id, voice.id, was_default=was_default)
            db.execute(update(VoicePreview).where(VoicePreview.voice_profile_id == voice.id)
                       .values(cache_key=None, wav=None, sha256=None, duration_ms=None))
        action = "operator_enable_voice" if voice.enabled else "operator_disable_voice"
        audit(request, db, admin, user, workspace, action, {
            "record_id": voice.id, "voice_label": voice.label, "before": {"enabled": current["enabled"]},
            "after": {"enabled": voice.enabled}, "default_cleared": was_default,
        }, payload.reason)
        return 200, voice_data(voice, default_id), PRIVATE_HEADERS

    response = idempotent(request, db, admin, f"admin.voice_availability:{workspace.id}:{voice_id}", {
        **payload.model_dump(mode="json"), "if_match": if_match,
    }, mutate, secret=True)
    response.headers.update(PRIVATE_HEADERS)
    return response
