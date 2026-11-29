from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field, field_validator, model_validator
from sqlalchemy import and_, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .accounts import Input, REDACT_HEADERS
from .contracts import ApiError, success
from .db import get_db, iso, utc_now
from .merchant import authorized_room, owned_row
from .models import Room
from .mutations import idempotent, require_etag
from .narration_audio import NarrationAudio
from .narration_models import NarrationScript, NarrationVersion
from .security import Principal, require_merchant


router = APIRouter()


DAILY_TIME = r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$"


class PlaybackWindow(Input):
    start: str = Field(pattern=DAILY_TIME)
    end: str = Field(pattern=DAILY_TIME)

    @model_validator(mode="after")
    def distinct_boundaries(self):
        if self.start == self.end:
            raise ValueError("讲解开始与结束时间不能相同")
        return self


class ScriptFields(Input):
    label: str | None = Field(default=None, min_length=1, max_length=80)
    lines: list[str] | None = Field(default=None, min_length=1, max_length=30)
    interval_seconds: int | None = Field(default=None, strict=True, ge=0, le=3600)
    playback_window: PlaybackWindow | None = None

    @field_validator("label")
    @classmethod
    def printable_label(cls, value: str | None) -> str | None:
        if value is not None and not value.isprintable():
            raise ValueError("讲解名称只能包含可见字符")
        return value

    @field_validator("lines")
    @classmethod
    def clean_lines(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        lines = [line.strip() for line in value]
        if any(not 1 <= len(line) <= 28 or not line.isprintable() for line in lines):
            raise ValueError("每句讲解须为 1 至 28 个可见字符")
        return lines


class CreateScript(ScriptFields):
    room_id: str = Field(min_length=1, max_length=36)
    label: str = Field(min_length=1, max_length=80)
    lines: list[str] = Field(min_length=1, max_length=30)
    interval_seconds: int = Field(strict=True, ge=0, le=3600)


def script_data(script: NarrationScript, version: NarrationVersion | None = None) -> dict:
    return {
        "id": script.id, "room_id": script.room_id, "label": script.label, "lines": script.lines,
        "interval_seconds": script.interval_seconds, "draft_revision": script.draft_revision,
        "playback_window": script.playback_window,
        "published_revision": script.published_revision, "published_label": version.label if version else None,
        "published_line_count": len(version.lines) if version else None,
        "published_interval_seconds": version.interval_seconds if version else None,
        "published_playback_window": version.playback_window if version else None,
        "published_at": iso(script.published_at), "updated_at": iso(script.updated_at),
    }


def script_headers(script: NarrationScript) -> dict:
    return {"ETag": f'"narration-{script.id}-{script.representation_revision}"', **REDACT_HEADERS}


def get_version(db: Session, script: NarrationScript, revision: int | None) -> NarrationVersion | None:
    if revision is None:
        return None
    return db.scalar(select(NarrationVersion).where(
        NarrationVersion.script_id == script.id, NarrationVersion.revision == revision,
        NarrationVersion.workspace_id == script.workspace_id, NarrationVersion.room_id == script.room_id,
    ))


def check_version(request: Request, script: NarrationScript) -> None:
    require_etag(request, script_headers(script)["ETag"], {
        "current_revision": script.representation_revision,
        "draft_revision": script.draft_revision,
        "published_revision": script.published_revision,
    }, "narration_version_conflict")


@router.get("/narration")
def list_scripts(request: Request, room_id: str | None = Query(default=None, max_length=36),
                 limit: int = Query(default=50, ge=1, le=100), cursor: str | None = Query(default=None, max_length=36),
                 principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    query = select(NarrationScript, NarrationVersion).outerjoin(NarrationVersion, and_(
        NarrationVersion.script_id == NarrationScript.id, NarrationVersion.revision == NarrationScript.published_revision,
        NarrationVersion.workspace_id == NarrationScript.workspace_id, NarrationVersion.room_id == NarrationScript.room_id,
    )).where(NarrationScript.workspace_id == principal.workspace_id)
    if room_id:
        owned_row(db, Room, room_id, principal.workspace_id)
        query = query.where(NarrationScript.room_id == room_id)
    if cursor:
        query = query.where(NarrationScript.id > cursor)
    rows = list(db.execute(query.order_by(NarrationScript.id).limit(limit + 1)))
    return success(request, {"items": [script_data(script, version) for script, version in rows[:limit]],
                             "next_cursor": rows[limit - 1][0].id if len(rows) > limit else None},
                   headers=REDACT_HEADERS)


@router.post("/narration")
def create_script(payload: CreateScript, request: Request, principal: Principal = Depends(require_merchant),
                  db: Session = Depends(get_db)):
    def mutate():
        authorized_room(db, payload.room_id, principal.workspace_id)
        script = NarrationScript(workspace_id=principal.workspace_id, **payload.model_dump())
        try:
            with db.begin_nested():
                db.add(script)
                db.flush()
        except IntegrityError as exc:
            existing = db.scalar(select(NarrationScript.id).where(
                NarrationScript.workspace_id == principal.workspace_id, NarrationScript.room_id == payload.room_id,
            ))
            if existing is None:
                raise
            raise ApiError(409, "narration_already_exists", "此房间已有讲解脚本，请编辑现有脚本",
                           {"script_id": existing}) from exc
        return 201, script_data(script), script_headers(script)

    return idempotent(request, db, principal, "merchant.create_narration", payload.model_dump(mode="json"), mutate)


@router.get("/narration/{script_id}")
def get_script(script_id: str, request: Request, principal: Principal = Depends(require_merchant),
               db: Session = Depends(get_db)):
    script = owned_row(db, NarrationScript, script_id, principal.workspace_id)
    return success(request, script_data(script, get_version(db, script, script.published_revision)),
                   headers=script_headers(script))


@router.patch("/narration/{script_id}")
def edit_script(script_id: str, payload: ScriptFields, request: Request, principal: Principal = Depends(require_merchant),
                db: Session = Depends(get_db)):
    script = owned_row(db, NarrationScript, script_id, principal.workspace_id, lock=True)
    check_version(request, script)
    authorized_room(db, script.room_id, principal.workspace_id)
    fields = payload.model_dump(exclude_unset=True)
    if not fields or any(value is None for key, value in fields.items() if key != "playback_window"):
        raise ApiError(422, "invalid_narration_update", "请提交需要更新的讲解字段")
    for field, value in fields.items():
        setattr(script, field, value)
    script.draft_revision += 1
    script.representation_revision += 1
    script.updated_at = utc_now()
    result, headers = script_data(script, get_version(db, script, script.published_revision)), script_headers(script)
    db.commit()
    return success(request, result, headers=headers)


@router.post("/narration/{script_id}/publish")
def publish_script(script_id: str, request: Request, principal: Principal = Depends(require_merchant),
                   db: Session = Depends(get_db)):
    def mutate():
        script = owned_row(db, NarrationScript, script_id, principal.workspace_id, lock=True)
        check_version(request, script)
        authorized_room(db, script.room_id, principal.workspace_id)
        now = utc_now()
        version = get_version(db, script, script.draft_revision)
        if version is None:
            version = NarrationVersion(script_id=script.id, revision=script.draft_revision, workspace_id=script.workspace_id,
                                       room_id=script.room_id, label=script.label, lines=list(script.lines),
                                       interval_seconds=script.interval_seconds, playback_window=script.playback_window,
                                       published_at=now)
            db.add(version)
        if script.published_revision != script.draft_revision:
            db.execute(delete(NarrationAudio).where(NarrationAudio.script_id == script.id))
            script.published_revision = script.draft_revision
            script.published_at = now
            script.updated_at = now
            script.representation_revision += 1
        return 200, script_data(script, version), script_headers(script)

    return idempotent(request, db, principal, f"merchant.publish_narration.{script_id}",
                      {"if_match": request.headers.get("if-match")}, mutate)


@router.post("/narration/{script_id}/withdraw")
def withdraw_script(script_id: str, request: Request, principal: Principal = Depends(require_merchant),
                    db: Session = Depends(get_db)):
    def mutate():
        script = owned_row(db, NarrationScript, script_id, principal.workspace_id, lock=True)
        check_version(request, script)
        if script.published_revision is not None:
            db.execute(delete(NarrationAudio).where(NarrationAudio.script_id == script.id))
            script.published_revision = None
            script.published_at = None
            script.updated_at = utc_now()
            script.representation_revision += 1
        return 200, script_data(script), script_headers(script)

    return idempotent(request, db, principal, f"merchant.withdraw_narration.{script_id}",
                      {"if_match": request.headers.get("if-match")}, mutate)
