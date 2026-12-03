"""Global voice pool managed by platform admins, and per-merchant assignment."""

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .accounts import Input, REDACT_HEADERS
from .room_grants import owner_workspace_id
from .contracts import ApiError, success
from .db import get_db
from .models import VoicePool, WorkspaceVoiceAssignment
from .security import Principal, require_admin

router = APIRouter(prefix="/admin/voices", tags=["admin"])


class CreateVoice(Input):
    provider: str = Field(default="minimax", max_length=24)
    provider_voice_id: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=100)
    model: str | None = Field(default=None, max_length=80)


class VoicePatch(Input):
    enabled: bool


def voice_data(voice: VoicePool) -> dict:
    return {"id": voice.id, "provider": voice.provider, "provider_voice_id": voice.provider_voice_id,
            "label": voice.label, "model": voice.model, "enabled": voice.enabled, "revision": voice.availability_revision}


@router.get("")
def list_voices(request: Request, db: Session = Depends(get_db),
                _admin: Principal = Depends(require_admin)):
    voices = db.scalars(select(VoicePool).order_by(VoicePool.label)).all()
    return success(request, {"items": [voice_data(v) for v in voices]}, headers=REDACT_HEADERS)


@router.post("")
def create_voice(payload: CreateVoice, request: Request, db: Session = Depends(get_db),
                 _admin: Principal = Depends(require_admin)):
    pid = payload.provider_voice_id.strip()
    if db.scalar(select(VoicePool.id).where(VoicePool.provider_voice_id == pid)):
        raise ApiError(409, "voice_taken", "该供应商音色已存在")
    voice = VoicePool(provider=payload.provider, provider_voice_id=pid,
                      label=payload.label.strip(), model=payload.model)
    db.add(voice)
    db.commit()
    return success(request, voice_data(voice), status=201, headers=REDACT_HEADERS)


@router.patch("/{voice_id}")
def update_voice(voice_id: str, payload: VoicePatch, request: Request,
                 db: Session = Depends(get_db), _admin: Principal = Depends(require_admin)):
    voice = db.get(VoicePool, voice_id)
    if voice is None:
        raise ApiError(404, "voice_not_found", "未找到该音色")
    voice.enabled = payload.enabled
    voice.availability_revision += 1
    db.commit()
    return success(request, voice_data(voice), headers=REDACT_HEADERS)


assignment_router = APIRouter(prefix="/admin/users/{user_id}/voice-assignments", tags=["admin"])


class VoiceAssignments(Input):
    voice_ids: list[str] = []


@assignment_router.get("")
def get_voice_assignments(user_id: str, request: Request, db: Session = Depends(get_db),
                          _admin: Principal = Depends(require_admin)):
    workspace_id = owner_workspace_id(db, user_id)
    ids = db.scalars(select(WorkspaceVoiceAssignment.voice_pool_id)
                     .where(WorkspaceVoiceAssignment.workspace_id == workspace_id)).all()
    return success(request, {"voice_ids": list(ids)}, headers=REDACT_HEADERS)


@assignment_router.put("")
def set_voice_assignments(user_id: str, payload: VoiceAssignments, request: Request,
                          db: Session = Depends(get_db), _admin: Principal = Depends(require_admin)):
    workspace_id = owner_workspace_id(db, user_id)
    selected = set(payload.voice_ids)
    existing_rows = db.scalars(select(WorkspaceVoiceAssignment).where(
        WorkspaceVoiceAssignment.workspace_id == workspace_id)).all()
    existing = {row.voice_pool_id for row in existing_rows}
    for vid in existing - selected:
        row = next(r for r in existing_rows if r.voice_pool_id == vid)
        db.delete(row)
    for vid in selected - existing:
        db.add(WorkspaceVoiceAssignment(workspace_id=workspace_id, voice_pool_id=vid))
    db.commit()
    return success(request, {"voice_ids": sorted(selected)})
