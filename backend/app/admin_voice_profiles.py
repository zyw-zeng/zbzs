from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .accounts import Input, audit, merchant
from .contracts import ApiError, success
from .db import get_db
from .models import VoiceProfile, WorkspaceSettings
from .mutations import idempotent
from .provision import record_voice_profile
from .room_grants import lock_audited_workspace
from .security import Principal, require_admin


router = APIRouter(prefix="/admin/users/{user_id}/voice-profiles")
Admin = Annotated[Principal, Depends(require_admin)]
Db = Annotated[Session, Depends(get_db)]
PRIVATE_HEADERS = {"Cache-Control": "private, no-store"}


class ApprovedVoiceInput(Input):
    provider_voice_id: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=100)


def voice_data(voice: VoiceProfile, default_id: str | None) -> dict:
    return {"id": voice.id, "provider_voice_id": voice.provider_voice_id, "label": voice.label,
            "enabled": voice.enabled, "is_default": voice.id == default_id}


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
        voice, changes = record_voice_profile(db, workspace.id, payload.provider_voice_id, payload.label)
        audit(request, db, admin, user, workspace, "operator_provision_voice", changes)
        return 201, voice_data(voice, None), PRIVATE_HEADERS

    response = idempotent(request, db, admin, f"admin.create_voice_profile:{workspace.id}",
                          payload.model_dump(mode="json"), mutate, secret=True)
    response.headers.update(PRIVATE_HEADERS)
    return response
