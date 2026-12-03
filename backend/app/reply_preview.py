"""Preview and evaluate published reply rules without creating a live decision."""

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from .accounts import Input
from .contracts import ApiError, success
from .db import get_read_snapshot, iso, utc_now
from .merchant import owned_row
from .models import Room, WorkspaceSettings, get_active_room_grant
from .reply_decisions import determine_reply, model_question
from .security import get_principal, require_merchant


router = APIRouter()
PRIVATE_HEADERS = {"Cache-Control": "private, no-store"}


class ReplyPreviewInput(Input):
    text: str = Field(min_length=1, max_length=400)

    @field_validator("text")
    @classmethod
    def reject_nul(cls, value: str) -> str:
        if "\0" in value:
            raise ValueError("试算文本含无效字符")
        return value


class ReplyExpectation(BaseModel):
    # A case label is exact. Only its input question is trimmed by ReplyPreviewInput.
    model_config = ConfigDict(extra="forbid")


class ValueExpectation(ReplyExpectation):
    value: str

    @field_validator("value")
    @classmethod
    def validate_value(cls, value: str) -> str:
        if "\0" in value or not value.strip():
            raise ValueError("期望值不得为空或包含无效字符")
        return value


class AnswerExpectation(ValueExpectation):
    kind: Literal["answer"]
    value: str = Field(min_length=1, max_length=1000)


class FallbackExpectation(ReplyExpectation):
    kind: Literal["fallback"]


class IgnoreExpectation(ReplyExpectation):
    kind: Literal["ignore"]


class CandidateExpectation(ValueExpectation):
    kind: Literal["candidate"]
    value: str = Field(min_length=1, max_length=80)


class EvaluationCase(ReplyPreviewInput):
    expect: Annotated[AnswerExpectation | FallbackExpectation | IgnoreExpectation | CandidateExpectation, Field(discriminator="kind")]


class ReplyEvaluationInput(Input):
    cases: list[EvaluationCase] = Field(min_length=1, max_length=20)


@dataclass(frozen=True)
class ReplyPreviewScope:
    workspace_id: str
    room_id: str
    now: datetime
    allow_playback: bool
    allow_model: bool
    model_mode: str

    def room_data(self) -> dict:
        return {"room_id": self.room_id, "as_of": iso(self.now), "allow_playback": self.allow_playback}


def preview_scope(db: Session, request: Request, room_id: str) -> ReplyPreviewScope:
    principal = require_merchant(get_principal(request, db))
    now = utc_now()
    room = owned_row(db, Room, room_id, principal.workspace_id)
    grant = get_active_room_grant(db, room.workspace_id, room.room_key, room.platform, now=now)
    if grant is None:
        raise ApiError(403, "room_authorization_required", "房间没有有效授权")

    settings = db.get(WorkspaceSettings, room.workspace_id)
    mode = settings.reply_model_mode if settings else "off"
    return ReplyPreviewScope(room.workspace_id, room.id, now, grant.allow_playback, grant.allow_model, mode)


def preview_result(db: Session, scope: ReplyPreviewScope, text: str) -> dict:
    rule = determine_reply(db, scope, text, scope.now)
    topics = []
    if rule.reason_code != "no_match":
        model_status = "not_applicable"
    elif scope.model_mode == "off":
        model_status = "disabled"
    elif not scope.allow_model:
        model_status = "forbidden"
    else:
        blocked, _, choices, _ = model_question(db, scope, text, scope.now)
        if blocked == "model_sensitive_input":
            model_status = "model_sensitive_input"
        elif choices:
            model_status = "eligible"
            topics = [choice["topic"] for choice in choices]
        else:
            model_status = "no_candidate"

    return {
        "rule": {"action": rule.action, "reason_code": rule.reason_code, "answer": rule.answer,
                 "evidence": rule.evidence, "expires_at": iso(rule.expires_at)},
        "model": {"mode": scope.model_mode, "status": model_status, "candidate_topics": topics},
    }


def normalize_line_endings(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


def expectation_matches(expected: AnswerExpectation | FallbackExpectation | IgnoreExpectation | CandidateExpectation, result: dict) -> bool:
    rule = result["rule"]
    if isinstance(expected, AnswerExpectation):
        answer = rule["answer"]
        return (rule["action"] == "speak" and answer is not None
                and normalize_line_endings(answer) == normalize_line_endings(expected.value))
    if isinstance(expected, FallbackExpectation):
        return rule["action"] == "fallback"
    if isinstance(expected, IgnoreExpectation):
        return rule["action"] == "ignore"
    model = result["model"]
    topic = normalize_line_endings(expected.value)
    return model["status"] == "eligible" and any(
        normalize_line_endings(choice) == topic for choice in model["candidate_topics"]
    )


@router.post("/rooms/{room_id}/reply-preview")
def preview_room_reply(room_id: str, payload: ReplyPreviewInput, request: Request,
                       db: Session = Depends(get_read_snapshot)):
    scope = preview_scope(db, request, room_id)
    return success(request, {**scope.room_data(), **preview_result(db, scope, payload.text)}, headers=PRIVATE_HEADERS)


@router.post("/rooms/{room_id}/reply-evaluation")
def evaluate_room_replies(room_id: str, payload: ReplyEvaluationInput, request: Request,
                          db: Session = Depends(get_read_snapshot)):
    scope = preview_scope(db, request, room_id)
    by_kind = {kind: {"total": 0, "passed": 0} for kind in ("answer", "fallback", "ignore", "candidate")}
    results = []
    for index, case in enumerate(payload.cases, start=1):
        result = preview_result(db, scope, case.text)
        passed = expectation_matches(case.expect, result)
        scores = by_kind[case.expect.kind]
        scores["total"] += 1
        scores["passed"] += passed
        results.append({"index": index, "passed": passed, **result})
    summary = {"total": len(payload.cases), "passed": sum(scores["passed"] for scores in by_kind.values()), "by_kind": by_kind}
    return success(request, {**scope.room_data(), "summary": summary, "results": results}, headers=PRIVATE_HEADERS)
