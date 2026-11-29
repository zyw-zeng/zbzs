"""Preview a room's published reply rules without creating a live decision."""

from types import SimpleNamespace

from fastapi import APIRouter, Depends, Request
from pydantic import Field, field_validator
from sqlalchemy.orm import Session

from .accounts import Input
from .contracts import ApiError, success
from .db import get_read_snapshot, iso, utc_now
from .merchant import owned_row
from .models import Room, WorkspaceSettings, get_active_room_grant
from .reply_decisions import determine_reply, model_question
from .security import get_principal, require_merchant


router = APIRouter()


class ReplyPreviewInput(Input):
    text: str = Field(min_length=1, max_length=400)

    @field_validator("text")
    @classmethod
    def reject_nul(cls, value: str) -> str:
        if "\0" in value:
            raise ValueError("试算文本含无效字符")
        return value


@router.post("/rooms/{room_id}/reply-preview")
def preview_room_reply(room_id: str, payload: ReplyPreviewInput, request: Request,
                       db: Session = Depends(get_read_snapshot)):
    principal = require_merchant(get_principal(request, db))
    now = utc_now()
    room = owned_row(db, Room, room_id, principal.workspace_id)
    grant = get_active_room_grant(db, room.workspace_id, room.room_key, room.platform, now=now)
    if grant is None:
        raise ApiError(403, "room_authorization_required", "房间没有有效授权")

    scope = SimpleNamespace(workspace_id=room.workspace_id, room_id=room.id)
    rule = determine_reply(db, scope, payload.text, now)
    settings = db.get(WorkspaceSettings, room.workspace_id)
    mode = settings.reply_model_mode if settings else "off"
    topics = []
    if rule.reason_code != "no_match":
        model_status = "not_applicable"
    elif mode == "off":
        model_status = "disabled"
    elif not grant.allow_model:
        model_status = "forbidden"
    else:
        blocked, _, choices, _ = model_question(db, scope, payload.text, now)
        if blocked == "model_sensitive_input":
            model_status = "model_sensitive_input"
        elif choices:
            model_status = "eligible"
            topics = [choice["topic"] for choice in choices]
        else:
            model_status = "no_candidate"

    return success(request, {
        "room_id": room.id, "as_of": iso(now), "allow_playback": grant.allow_playback,
        "rule": {"action": rule.action, "reason_code": rule.reason_code, "answer": rule.answer,
                 "evidence": rule.evidence, "expires_at": iso(rule.expires_at)},
        "model": {"mode": mode, "status": model_status, "candidate_topics": topics},
    }, headers={"Cache-Control": "private, no-store"})
