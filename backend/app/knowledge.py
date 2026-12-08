import asyncio
import io
import wave
from datetime import datetime
from types import SimpleNamespace
from unicodedata import normalize

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import AwareDatetime, Field, field_validator
from sqlalchemy import and_, case, delete, func, select
from sqlalchemy.orm import Session

from .adapters.minimax import TtsError
from .accounts import Input, REDACT_HEADERS
from .contracts import ApiError, success
from .db import as_utc, get_db, iso, reserve_sqlite_writer, utc_now
from .knowledge_generation import delete_faq, faq_items_for, replace_faq
from .narration_generation import (NARRATION_COUNT, append_narration_lines, narration_lines_for,
                                   refresh_narration_lines, regenerate_narration_line, replace_narration_lines,
                                   split_segments)
from .knowledge_models import ProductFact, ProductFactVersion
from .merchant import authorized_room, bound_model, owned_row
from .model_router import ModelSelectorRouter, SelectorError
from .models import NarrationLine, Room, VoicePool, VoiceProfile, WorkspaceSettings
from .audio_cache import audio_fingerprint
from .narration_audio import NarrationLineAudio
from .prewarm_narration_lines import NarrationLineAudioKey, store_line_audio
from .tts_router import DEFAULT_QWEN_INSTRUCTION, QWEN_TTS, TTSRouter, synthesize_voice
from .mutations import idempotent, require_etag
from .security import Principal, get_principal, require_merchant


router = APIRouter()


def _narration_model_error(error: SelectorError) -> ApiError:
    """将模型失败转换为前端可展示的错误，避免短模板伪装成完整话术。"""
    reason = error.code
    if reason == "model_unavailable":
        return ApiError(503, "model_unavailable", "未配置可用的大模型，请先检查供应商、API Key 和模型配置。", {"reason": reason})
    if reason == "model_timeout":
        return ApiError(504, "model_timeout", "大模型响应超时，本条话术没有生成，请稍后重试。", {"reason": reason})
    if reason == "model_invalid_result":
        return ApiError(502, "model_invalid_result", "大模型返回的话术不是完整直播稿，本条没有保存，请重试或检查模型配置。", {"reason": reason})
    return ApiError(502, "model_call_failed", "大模型生成话术失败，本条没有保存，请稍后重试。", {"reason": reason})


class FactFields(Input):
    product: str | None = Field(default=None, min_length=1, max_length=80)
    fact: str | None = Field(default=None, min_length=1, max_length=20000)
    expires_at: AwareDatetime | None = None

    @field_validator("expires_at", mode="before")
    @classmethod
    def require_datetime_text(cls, value):
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value)
            except ValueError as exc:
                raise ValueError("请提供含时区的 ISO 日期时间") from exc
        if value is not None and not isinstance(value, (str, datetime)):
            raise ValueError("请提供含时区的 ISO 日期时间")
        return value

    @field_validator("expires_at")
    @classmethod
    def normalize_expiry(cls, value: datetime | None) -> datetime | None:
        return as_utc(value) if value is not None else None


class CreateFact(FactFields):
    room_id: str = Field(min_length=1, max_length=36)
    product: str = Field(min_length=1, max_length=80)
    fact: str = Field(min_length=1, max_length=20000)


def fact_data(fact: ProductFact, published_expires_at: datetime | None = None) -> dict:
    return {
        "id": fact.id, "room_id": fact.room_id, "product": fact.product, "fact": fact.fact,
        "knowledge": fact.knowledge, "knowledge_status": fact.knowledge_status,
        "expires_at": iso(fact.expires_at),
        "draft_revision": fact.draft_revision, "published_revision": fact.published_revision,
        "published_at": iso(fact.published_at), "published_expires_at": iso(published_expires_at),
        "updated_at": iso(fact.updated_at),
    }


def fact_headers(fact: ProductFact) -> dict:
    return {"ETag": f'"knowledge-{fact.id}-{fact.representation_revision}"', **REDACT_HEADERS}


def fact_version(db: Session, fact: ProductFact, revision: int | None) -> ProductFactVersion | None:
    if revision is None:
        return None
    return db.scalar(select(ProductFactVersion).where(
        ProductFactVersion.fact_id == fact.id, ProductFactVersion.revision == revision,
        ProductFactVersion.workspace_id == fact.workspace_id, ProductFactVersion.room_id == fact.room_id,
    ))


def published_expiry(db: Session, fact: ProductFact) -> datetime | None:
    version = fact_version(db, fact, fact.published_revision)
    return version.expires_at if version else None


def check_version(request: Request, fact: ProductFact) -> None:
    require_etag(request, fact_headers(fact)["ETag"], {
        "current_revision": fact.representation_revision,
        "draft_revision": fact.draft_revision,
        "published_revision": fact.published_revision,
    }, "knowledge_version_conflict")


def _progress_map(db: Session, fact_ids: list[str]) -> dict:
    """批量统计各商品的话术/已确认/音频段数量，供列表展示进度。"""
    if not fact_ids:
        return {}
    narration = db.execute(select(
        NarrationLine.fact_id,
        func.count(NarrationLine.id),
        func.count(case((NarrationLine.status == "confirmed", NarrationLine.id))),
    ).where(NarrationLine.fact_id.in_(fact_ids)).group_by(NarrationLine.fact_id)).all()
    audio = db.execute(select(
        NarrationLine.fact_id,
        func.count(NarrationLineAudio.line_id),
    ).join(NarrationLine, NarrationLine.id == NarrationLineAudio.line_id).where(
        NarrationLine.fact_id.in_(fact_ids), NarrationLine.status == "confirmed",
    ).group_by(NarrationLine.fact_id)).all()
    confirmed_texts = db.execute(select(NarrationLine.fact_id, NarrationLine.text).where(
        NarrationLine.fact_id.in_(fact_ids), NarrationLine.status == "confirmed")).all()
    segments_map: dict = {}
    for fact_id, text in confirmed_texts:
        segments_map[fact_id] = segments_map.get(fact_id, 0) + len(split_segments(text))
    result: dict = {}
    for fact_id, total, confirmed in narration:
        result[fact_id] = {"narration_total": total or 0, "narration_confirmed": confirmed or 0,
                           "narration_segments": segments_map.get(fact_id, 0), "audio_ready": 0}
    for fact_id, audio_count in audio:
        result.setdefault(fact_id, {"narration_total": 0, "narration_confirmed": 0,
                                    "narration_segments": 0, "audio_ready": 0})
        result[fact_id]["audio_ready"] = audio_count or 0
    return result


@router.get("/products")
def list_facts(request: Request, room_id: str | None = Query(default=None, max_length=36),
               limit: int = Query(default=50, ge=1, le=100), cursor: str | None = Query(default=None, max_length=36),
               principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    query = select(ProductFact, ProductFactVersion.expires_at).outerjoin(ProductFactVersion, and_(
        ProductFactVersion.fact_id == ProductFact.id, ProductFactVersion.revision == ProductFact.published_revision,
        ProductFactVersion.workspace_id == ProductFact.workspace_id, ProductFactVersion.room_id == ProductFact.room_id,
    )).where(ProductFact.workspace_id == principal.workspace_id)
    if room_id:
        owned_row(db, Room, room_id, principal.workspace_id)
        query = query.where(ProductFact.room_id == room_id)
    if cursor:
        query = query.where(ProductFact.id > cursor)
    rows = list(db.execute(query.order_by(ProductFact.id).limit(limit + 1)))
    page = rows[:limit]
    progress = _progress_map(db, [fact.id for fact, _ in page])
    items = []
    for fact, expires in page:
        data = fact_data(fact, expires)
        data.update(progress.get(fact.id, {"narration_total": 0, "narration_confirmed": 0, "audio_ready": 0}))
        items.append(data)
    return success(request, {"items": items,
                             "next_cursor": rows[limit - 1][0].id if len(rows) > limit else None},
                   headers=REDACT_HEADERS)


@router.post("/products")
def create_fact(payload: CreateFact, request: Request, principal: Principal = Depends(require_merchant),
                db: Session = Depends(get_db)):
    def mutate():
        authorized_room(db, payload.room_id, principal.workspace_id)
        fact = ProductFact(workspace_id=principal.workspace_id, **payload.model_dump())
        db.add(fact)
        db.flush()
        return 201, fact_data(fact), fact_headers(fact)

    return idempotent(request, db, principal, "merchant.create_knowledge", payload.model_dump(mode="json"), mutate)


@router.get("/products/{fact_id}")
def get_fact(fact_id: str, request: Request, principal: Principal = Depends(require_merchant),
             db: Session = Depends(get_db)):
    fact = owned_row(db, ProductFact, fact_id, principal.workspace_id)
    data = fact_data(fact, published_expiry(db, fact))
    data.update(_progress_map(db, [fact.id]).get(fact.id, {
        "narration_total": 0, "narration_confirmed": 0, "narration_segments": 0, "audio_ready": 0}))
    return success(request, data, headers=fact_headers(fact))


@router.patch("/products/{fact_id}")
def edit_fact(fact_id: str, payload: FactFields, request: Request, principal: Principal = Depends(require_merchant),
              db: Session = Depends(get_db)):
    fact = owned_row(db, ProductFact, fact_id, principal.workspace_id, lock=True)
    check_version(request, fact)
    authorized_room(db, fact.room_id, principal.workspace_id)
    updates = payload.model_dump(exclude_unset=True)
    if not updates or any(value is None and field != "expires_at" for field, value in updates.items()):
        raise ApiError(422, "invalid_knowledge_update", "请提交需要更新的商品事实字段")
    for field, value in updates.items():
        setattr(fact, field, value)
    fact.draft_revision += 1
    fact.representation_revision += 1
    fact.updated_at = utc_now()
    result, headers = fact_data(fact, published_expiry(db, fact)), fact_headers(fact)
    db.commit()
    return success(request, result, headers=headers)


@router.delete("/products/{fact_id}")
def delete_fact(fact_id: str, request: Request, principal: Principal = Depends(require_merchant),
                db: Session = Depends(get_db)):
    def mutate():
        fact = owned_row(db, ProductFact, fact_id, principal.workspace_id, lock=True)
        deleted_id = fact.id
        _purge_fact(db, fact)
        return 200, {"id": deleted_id, "deleted": True}, REDACT_HEADERS

    return idempotent(request, db, principal, f"merchant.delete_knowledge.{fact_id}", {}, mutate)


class BatchDeleteInput(Input):
    ids: list[str] = Field(min_length=1, max_length=100)


def _purge_fact(db: Session, fact: ProductFact) -> None:
    """删除商品及其话术、话术音频、版本与生成的 FAQ。"""
    line_ids = db.scalars(select(NarrationLine.id).where(NarrationLine.fact_id == fact.id)).all()
    if line_ids:
        db.execute(delete(NarrationLineAudio).where(NarrationLineAudio.line_id.in_(line_ids)))
        db.execute(delete(NarrationLine).where(NarrationLine.fact_id == fact.id))
    db.execute(delete(ProductFactVersion).where(ProductFactVersion.fact_id == fact.id))
    delete_faq(db, fact)
    db.delete(fact)


@router.post("/products/batch-delete")
def batch_delete_facts(payload: BatchDeleteInput, request: Request,
                       principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    def mutate():
        deleted = 0
        for fact_id in payload.ids:
            fact = db.get(ProductFact, fact_id)
            if fact is None or fact.workspace_id != principal.workspace_id:
                continue
            _purge_fact(db, fact)
            deleted += 1
        return 200, {"deleted": deleted, "requested": len(payload.ids)}, REDACT_HEADERS

    return idempotent(request, db, principal, "merchant.batch_delete_knowledge",
                      payload.model_dump(mode="json"), mutate)


@router.post("/products/{fact_id}/publish")
def publish_fact(fact_id: str, request: Request, principal: Principal = Depends(require_merchant),
                 db: Session = Depends(get_db)):
    def mutate():
        fact = owned_row(db, ProductFact, fact_id, principal.workspace_id, lock=True)
        check_version(request, fact)
        authorized_room(db, fact.room_id, principal.workspace_id)
        if fact.knowledge_status != "confirmed":
            raise ApiError(422, "knowledge_not_confirmed", "请先确认知识库")
        confirmed = db.scalars(select(NarrationLine).where(
            NarrationLine.fact_id == fact.id, NarrationLine.status == "confirmed",
            NarrationLine.enabled.is_(True))).all()
        if not confirmed:
            raise ApiError(422, "narration_not_confirmed", "请先生成并确认讲解话术")
        total_segments = sum(len(split_segments(line.text)) for line in confirmed)
        audio_segments = db.scalar(select(func.count(NarrationLineAudio.line_id)).where(
            NarrationLineAudio.line_id.in_([line.id for line in confirmed]))) or 0
        if audio_segments < total_segments:
            raise ApiError(422, "audio_missing", "请先生成全部讲解音频")
        now = utc_now()
        version = fact_version(db, fact, fact.draft_revision)
        if version is None:
            version = ProductFactVersion(fact_id=fact.id, revision=fact.draft_revision,
                                         workspace_id=fact.workspace_id, room_id=fact.room_id,
                                         product=fact.product, fact=fact.fact,
                                         expires_at=fact.expires_at, published_at=now)
            db.add(version)
        fact.published_revision = fact.draft_revision
        fact.published_at = now
        fact.updated_at = now
        fact.representation_revision += 1
        replace_faq(db, fact, faq_items_for(fact))
        return 200, fact_data(fact, version.expires_at), fact_headers(fact)

    return idempotent(request, db, principal, f"merchant.publish_knowledge.{fact_id}",
                      {"if_match": request.headers.get("if-match")}, mutate)


@router.post("/products/{fact_id}/withdraw")
def withdraw_fact(fact_id: str, request: Request, principal: Principal = Depends(require_merchant),
                  db: Session = Depends(get_db)):
    def mutate():
        fact = owned_row(db, ProductFact, fact_id, principal.workspace_id, lock=True)
        check_version(request, fact)
        if fact.published_revision is not None:
            fact.published_revision = None
            fact.published_at = None
            fact.updated_at = utc_now()
            fact.representation_revision += 1
        return 200, fact_data(fact), fact_headers(fact)

    return idempotent(request, db, principal, f"merchant.withdraw_knowledge.{fact_id}",
                      {"if_match": request.headers.get("if-match")}, mutate)


class NarrationGenerate(Input):
    count: int = Field(default=15, ge=1, le=50)


class NarrationGenerateOne(Input):
    position: int = Field(ge=1, le=50)
    replace: bool = False


class NarrationAppend(Input):
    count: int = Field(default=5, ge=1, le=50)


class NarrationConfirm(Input):
    line_ids: list[str] | None = None
    confirm_all: bool = False


class NarrationRegenerate(Input):
    feedback: str | None = Field(default=None, max_length=400)


class NarrationAudioGenerate(Input):
    force: bool = False


def narration_line_data(line: NarrationLine, audio_ready: bool = False) -> dict:
    return {"id": line.id, "position": line.position, "text": line.text,
            "angle": line.angle, "emotion": line.emotion, "emotion_segments": line.emotion_segments or [], "status": line.status, "enabled": line.enabled,
            "audio_ready": audio_ready}


def _line_audio_ready(db, lines: list[NarrationLine]) -> dict[str, bool]:
    """每句话术是否已生成完整音频（按该行应有的分段数判断）。"""
    if not lines:
        return {}
    stored = dict(db.execute(select(NarrationLineAudio.line_id, func.count())
                             .where(NarrationLineAudio.line_id.in_([line.id for line in lines]))
                             .group_by(NarrationLineAudio.line_id)).all())
    ready: dict[str, bool] = {}
    for line in lines:
        expected = len(split_segments(line.text))
        ready[line.id] = expected > 0 and stored.get(line.id, 0) >= expected
    return ready


def _narration_lines(db, fact: ProductFact) -> list[NarrationLine]:
    return list(db.scalars(select(NarrationLine).where(
        NarrationLine.workspace_id == fact.workspace_id, NarrationLine.fact_id == fact.id,
    ).order_by(NarrationLine.position)))


def _pause_ms(text: str) -> int:
    """根据片段末尾标点确定主播自然停顿长度。"""
    value = text.rstrip()
    if value.endswith(("。", "！", "？")):
        return 320
    if value.endswith(("；", "：")):
        return 220
    if value.endswith(("，", "、")):
        return 120
    return 180


def _concat_wav(parts: list[bytes], pauses_ms: list[int] | None = None) -> bytes | None:
    """把同一话术的多段音频拼回一条完整音频，并在片段之间加入停顿。"""
    frames = bytearray()
    params = None
    for index, data in enumerate(parts):
        try:
            with wave.open(io.BytesIO(data), "rb") as reader:
                current = reader.getparams()
                if params is None:
                    params = current
                elif (current.nchannels, current.sampwidth, current.framerate) != (
                        params.nchannels, params.sampwidth, params.framerate):
                    return None
                frames.extend(reader.readframes(reader.getnframes()))
                if pauses_ms is not None and index < len(parts) - 1:
                    silence_frames = int(params.framerate * pauses_ms[index] / 1000)
                    frames.extend(b"\x00" * silence_frames * params.nchannels * params.sampwidth)
        except (EOFError, wave.Error):
            return None
    if params is None or not frames:
        return None
    out = io.BytesIO()
    with wave.open(out, "wb") as writer:
        writer.setparams(params)
        writer.writeframes(bytes(frames))
    return out.getvalue()


@router.get("/narration-lines/{line_id}/audio")
def line_audio(line_id: str, request: Request, principal: Principal = Depends(require_merchant),
               db: Session = Depends(get_db)):
    """返回一条话术对应的完整音频（内部多段拼接，对前端表现为一条）。"""
    line = owned_row(db, NarrationLine, line_id, principal.workspace_id)
    rows = db.scalars(select(NarrationLineAudio).where(
        NarrationLineAudio.line_id == line.id,
    ).order_by(NarrationLineAudio.segment_index)).all()
    if not rows:
        raise ApiError(404, "audio_not_ready", "该话术还没有生成音频")
    segment_texts = split_segments(line.text)
    wav = _concat_wav([row.wav for row in rows], [_pause_ms(text) for text in segment_texts])
    if wav is None:
        raise ApiError(404, "audio_not_ready", "该话术音频不可用")
    return Response(content=wav, media_type="audio/wav", headers=REDACT_HEADERS)


@router.get("/products/{fact_id}/narration")
def list_narration(fact_id: str, request: Request, principal: Principal = Depends(require_merchant),
                   db: Session = Depends(get_db)):
    fact = owned_row(db, ProductFact, fact_id, principal.workspace_id)
    lines = _narration_lines(db, fact)
    ready = _line_audio_ready(db, lines)
    return success(request, {"items": [narration_line_data(line, ready.get(line.id, False)) for line in lines]},
                   headers=REDACT_HEADERS)


@router.post("/products/{fact_id}/narration/generate")
def generate_narration(fact_id: str, payload: NarrationGenerate, request: Request):
    with request.app.state.session_factory() as read_db:
        principal = require_merchant(get_principal(request, read_db))
        fact = owned_row(read_db, ProductFact, fact_id, principal.workspace_id)
        authorized_room(read_db, fact.room_id, principal.workspace_id)
        binding = bound_model(read_db, principal.workspace_id)
        model = binding["model"] if binding else None
        snapshot = SimpleNamespace(product=fact.product, fact=fact.fact, knowledge=fact.knowledge,
                                   workspace_id=fact.workspace_id, room_id=fact.room_id)
    narration_router = ModelSelectorRouter.from_env()
    if not narration_router.configured:
        raise _narration_model_error(SelectorError("model_unavailable"))
    try:
        lines = narration_lines_for(snapshot, narration_router, payload.count, model)
    except SelectorError as error:
        raise _narration_model_error(error) from None
    with request.app.state.session_factory() as db:
        reserve_sqlite_writer(db)

        def mutate():
            fact = owned_row(db, ProductFact, fact_id, principal.workspace_id, lock=True)
            authorized_room(db, fact.room_id, principal.workspace_id)
            replace_narration_lines(db, fact, lines, status="draft")
            return 200, {"items": [narration_line_data(line) for line in _narration_lines(db, fact)]}, REDACT_HEADERS

        return idempotent(request, db, principal, f"merchant.generate_narration.{fact_id}",
                          {"count": payload.count}, mutate)


@router.post("/products/{fact_id}/narration/generate-one")
def generate_narration_one(fact_id: str, payload: NarrationGenerateOne, request: Request):
    """逐条生成一条话术，供前端串行展示实时进度。"""
    with request.app.state.session_factory() as read_db:
        principal = require_merchant(get_principal(request, read_db))
        fact = owned_row(read_db, ProductFact, fact_id, principal.workspace_id)
        authorized_room(read_db, fact.room_id, principal.workspace_id)
        binding = bound_model(read_db, principal.workspace_id)
        model = binding["model"] if binding else None
        snapshot = SimpleNamespace(product=fact.product, fact=fact.fact, knowledge=fact.knowledge,
                                   workspace_id=fact.workspace_id, room_id=fact.room_id)
    router = ModelSelectorRouter.from_env()
    try:
        # The model needs the requested sequence number to vary the angle.
        text, angle, emotion, emotion_segments = asyncio.run(router.generate_narration(
            fact.product, fact.fact, payload.position, model=model, knowledge=fact.knowledge))
    except SelectorError as error:
        # 已配置模型但调用失败时不能静默保存短模板，否则页面会误显示“完整话术”。
        # 兜底模板只保留给明确允许降级的离线/演示流程。
        raise _narration_model_error(error) from None
    with request.app.state.session_factory() as db:
        reserve_sqlite_writer(db)

        def mutate():
            fact_row = owned_row(db, ProductFact, fact_id, principal.workspace_id, lock=True)
            authorized_room(db, fact_row.room_id, principal.workspace_id)
            if payload.replace:
                db.execute(delete(NarrationLine).where(NarrationLine.fact_id == fact_row.id))
            existing = db.scalar(select(NarrationLine).where(
                NarrationLine.fact_id == fact_row.id, NarrationLine.position == payload.position))
            if existing is not None:
                db.delete(existing)
            line = NarrationLine(workspace_id=fact_row.workspace_id, fact_id=fact_row.id,
                                 position=payload.position, text=text, angle=angle, emotion=emotion,
                                 emotion_segments=emotion_segments, status="draft")
            db.add(line)
            db.flush()
            return 200, narration_line_data(line), REDACT_HEADERS

        return idempotent(request, db, principal, f"merchant.generate_narration_one.{fact_id}.{payload.position}",
                          payload.model_dump(mode="json"), mutate)


@router.post("/products/{fact_id}/narration/append")
def append_narration(fact_id: str, payload: NarrationAppend, request: Request):
    with request.app.state.session_factory() as read_db:
        principal = require_merchant(get_principal(request, read_db))
        fact = owned_row(read_db, ProductFact, fact_id, principal.workspace_id)
        authorized_room(read_db, fact.room_id, principal.workspace_id)
        binding = bound_model(read_db, principal.workspace_id)
        model = binding["model"] if binding else None
        snapshot = SimpleNamespace(product=fact.product, fact=fact.fact, knowledge=fact.knowledge,
                                   workspace_id=fact.workspace_id, room_id=fact.room_id)
    narration_router = ModelSelectorRouter.from_env()
    if not narration_router.configured:
        raise _narration_model_error(SelectorError("model_unavailable"))
    try:
        lines = narration_lines_for(snapshot, narration_router, payload.count, model)
    except SelectorError as error:
        raise _narration_model_error(error) from None
    with request.app.state.session_factory() as db:
        reserve_sqlite_writer(db)

        def mutate():
            fact = owned_row(db, ProductFact, fact_id, principal.workspace_id, lock=True)
            authorized_room(db, fact.room_id, principal.workspace_id)
            existing_max = db.scalar(select(func.max(NarrationLine.position)).where(
                NarrationLine.fact_id == fact.id)) or 0
            for offset, item in enumerate(lines):
                text, angle, emotion = item[:3]
                emotion_segments = item[3] if len(item) > 3 else []
                db.add(NarrationLine(workspace_id=fact.workspace_id, fact_id=fact.id,
                                     position=existing_max + offset + 1, text=text, angle=angle, emotion=emotion, emotion_segments=emotion_segments, status="draft"))
            return 200, {"added": len(lines), "items": [narration_line_data(line) for line in _narration_lines(db, fact)]}, REDACT_HEADERS

        return idempotent(request, db, principal, f"merchant.append_narration.{fact_id}",
                          {"count": payload.count}, mutate)


@router.post("/products/{fact_id}/narration/confirm")
def confirm_narration(fact_id: str, payload: NarrationConfirm, request: Request,
                      principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    def mutate():
        fact = owned_row(db, ProductFact, fact_id, principal.workspace_id, lock=True)
        authorized_room(db, fact.room_id, principal.workspace_id)
        query = select(NarrationLine).where(
            NarrationLine.workspace_id == fact.workspace_id, NarrationLine.fact_id == fact.id)
        if payload.confirm_all:
            lines = db.scalars(query).all()
        elif payload.line_ids:
            lines = db.scalars(query.where(NarrationLine.id.in_(payload.line_ids))).all()
        else:
            raise ApiError(422, "invalid_narration_confirm", "请指定要确认的话术或使用一键确认")
        confirmed = 0
        for line in lines:
            if line.status != "confirmed":
                line.status = "confirmed"
                confirmed += 1
        return 200, {"confirmed": confirmed}, REDACT_HEADERS

    return idempotent(request, db, principal, f"merchant.confirm_narration.{fact_id}",
                      payload.model_dump(mode="json"), mutate)


@router.post("/narration-lines/{line_id}/regenerate")
def regenerate_narration(line_id: str, payload: NarrationRegenerate, request: Request):
    with request.app.state.session_factory() as read_db:
        principal = require_merchant(get_principal(request, read_db))
        line = owned_row(read_db, NarrationLine, line_id, principal.workspace_id)
        fact = owned_row(read_db, ProductFact, line.fact_id, principal.workspace_id)
        binding = bound_model(read_db, principal.workspace_id)
        model = binding["model"] if binding else None
        product, fact_text, position, knowledge = fact.product, fact.fact, line.position, fact.knowledge
    try:
        text, angle, emotion, emotion_segments = asyncio.run(ModelSelectorRouter.from_env().generate_narration(
            product, fact_text, position, feedback=payload.feedback, model=model, knowledge=knowledge))
    except SelectorError as error:
        raise _narration_model_error(error) from None
    with request.app.state.session_factory() as db:
        reserve_sqlite_writer(db)

        def mutate():
            line = owned_row(db, NarrationLine, line_id, principal.workspace_id, lock=True)
            if text is not None:
                line.text = text
                line.angle = angle or line.angle
                line.emotion = emotion
                line.emotion_segments = emotion_segments
            line.status = "draft"
            return 200, narration_line_data(line), REDACT_HEADERS

        return idempotent(request, db, principal, f"merchant.regenerate_narration.{line_id}",
                          payload.model_dump(mode="json"), mutate)


class KnowledgeUpdate(Input):
    knowledge: dict | None = None


class EnrichInput(Input):
    prompt: str | None = Field(default=None, max_length=400)
    current: dict | None = None


KNOWLEDGE_FIELDS = ("category", "brand_origin", "specs", "selling_points",
                    "audience_scenes", "material", "care", "usage", "objections", "differentiation")
KNOWLEDGE_LIST_FIELDS = ("selling_points", "objections")


def _as_list(value) -> list[str]:
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    return []


def _as_text(value) -> str:
    if isinstance(value, list):
        return "\n".join(str(item).strip() for item in value if str(item).strip())
    return str(value).strip() if value else ""


def _merge_knowledge(current: dict | None, generated: dict) -> dict:
    """增量合并：已有内容保持不变，只补空白字段。"""
    merged: dict = {}
    for key in KNOWLEDGE_FIELDS:
        existing = (current or {}).get(key)
        if key in KNOWLEDGE_LIST_FIELDS:
            points = _as_list(existing)
            merged[key] = points or _as_list(generated.get(key))
        else:
            text = _as_text(existing)
            merged[key] = text or _as_text(generated.get(key))
    return merged


@router.post("/products/{fact_id}/enrich")
def enrich_fact(fact_id: str, request: Request, payload: EnrichInput | None = None):
    with request.app.state.session_factory() as read_db:
        principal = require_merchant(get_principal(request, read_db))
        fact = owned_row(read_db, ProductFact, fact_id, principal.workspace_id)
        authorized_room(read_db, fact.room_id, principal.workspace_id)
        router = ModelSelectorRouter.from_env()
        if not router.configured:
            raise ApiError(503, "model_unavailable", "未配置可用的大模型")
        binding = bound_model(read_db, principal.workspace_id)
        model = binding["model"] if binding else None
        product, fact_text = fact.product, fact.fact
    current = payload.current if payload else None
    try:
        generated = asyncio.run(router.enrich_knowledge(product, fact_text, model=model,
                                                        prompt=payload.prompt if payload else None,
                                                        current=current))
    except SelectorError as error:
        reason = error.code
        if reason == "model_invalid_result":
            message = "AI 输出的知识库格式不完整（常见于商品事实过长导致输出被截断），已自动重试仍失败，请再试一次或先精简商品事实。"
        elif reason == "model_timeout":
            message = "AI 响应超时，请稍后重试。"
        else:
            message = "大模型补全失败，请稍后重试。"
        raise ApiError(502, "model_call_failed", message, {"reason": reason}) from None
    knowledge = _merge_knowledge(current, generated)
    with request.app.state.session_factory() as db:
        reserve_sqlite_writer(db)

        def mutate():
            fact = owned_row(db, ProductFact, fact_id, principal.workspace_id, lock=True)
            authorized_room(db, fact.room_id, principal.workspace_id)
            fact.knowledge = knowledge
            fact.knowledge_status = "draft"
            fact.representation_revision += 1
            fact.updated_at = utc_now()
            return 200, fact_data(fact), fact_headers(fact)

        return idempotent(request, db, principal, f"merchant.enrich_knowledge.{fact_id}", {}, mutate)


@router.post("/products/{fact_id}/knowledge")
def confirm_knowledge(fact_id: str, payload: KnowledgeUpdate, request: Request,
                      principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    def mutate():
        fact = owned_row(db, ProductFact, fact_id, principal.workspace_id, lock=True)
        authorized_room(db, fact.room_id, principal.workspace_id)
        if payload.knowledge is not None:
            fact.knowledge = payload.knowledge
        if not fact.knowledge:
            raise ApiError(422, "knowledge_missing", "请先补全核实知识库")
        fact.knowledge_status = "confirmed"
        fact.representation_revision += 1
        fact.updated_at = utc_now()
        return 200, fact_data(fact), fact_headers(fact)

    return idempotent(request, db, principal, f"merchant.confirm_knowledge.{fact_id}",
                      payload.model_dump(mode="json"), mutate)


@router.patch("/products/{fact_id}/knowledge")
def edit_knowledge(fact_id: str, payload: KnowledgeUpdate, request: Request,
                   principal: Principal = Depends(require_merchant), db: Session = Depends(get_db)):
    """保存用户手动编辑后的知识库（草稿态，不自动确认）。"""
    fact = owned_row(db, ProductFact, fact_id, principal.workspace_id, lock=True)
    check_version(request, fact)
    authorized_room(db, fact.room_id, principal.workspace_id)
    if not payload.knowledge:
        raise ApiError(422, "knowledge_missing", "请提供知识库内容")
    fact.knowledge = payload.knowledge
    fact.knowledge_status = "draft"
    fact.representation_revision += 1
    fact.updated_at = utc_now()
    result, headers = fact_data(fact), fact_headers(fact)
    db.commit()
    return success(request, result, headers=headers)


def _default_voice(db: Session, workspace_id: str):
    """解析工作区当前默认音色（VoiceProfile 或下发的全局 VoicePool）。"""
    settings = db.get(WorkspaceSettings, workspace_id)
    vid = settings.voice_profile_id if settings else None
    if not vid:
        return None
    profile = db.get(VoiceProfile, vid)
    if profile is not None and profile.enabled:
        return {"id": profile.id, "provider_voice_id": profile.provider_voice_id,
                "provider": profile.provider, "model": profile.model or None,
                "availability_revision": profile.availability_revision}
    pool = db.get(VoicePool, vid)
    if pool is not None and pool.enabled:
        return {"id": pool.id, "provider_voice_id": pool.provider_voice_id,
                "provider": pool.provider, "model": pool.model or None,
                "availability_revision": pool.availability_revision}
    return None


@router.post("/products/{fact_id}/audio")
def generate_audio(fact_id: str, request: Request):
    """为已确认的话术按自然段生成讲解音频（TTS），发布前执行。"""
    with request.app.state.session_factory() as read_db:
        principal = require_merchant(get_principal(request, read_db))
        fact = owned_row(read_db, ProductFact, fact_id, principal.workspace_id)
        authorized_room(read_db, fact.room_id, principal.workspace_id)
        lines = [(line.id, line.text, line.emotion, line.emotion_segments or []) for line in read_db.scalars(select(NarrationLine).where(
            NarrationLine.fact_id == fact.id, NarrationLine.status == "confirmed",
            NarrationLine.enabled.is_(True))).all()]
        if not lines:
            raise ApiError(422, "narration_not_confirmed", "请先生成并确认讲解话术")
        voice = _default_voice(read_db, fact.workspace_id)
        if voice is None:
            raise ApiError(503, "voice_unavailable", "工作区没有可用的默认音色，请先在直播配置选择音色")
        speech = TTSRouter.from_env()
        profile = speech.cache_profile
        workspace_id = fact.workspace_id
        existing_rows = read_db.execute(select(NarrationLineAudio.line_id, NarrationLineAudio.segment_index,
                                               NarrationLineAudio.cache_key).where(
            NarrationLineAudio.line_id.in_([line_id for line_id, _, _, _ in lines]))).all()
        existing = {(line_id, segment_index): cache_key for line_id, segment_index, cache_key in existing_rows}

    # 每条话术按自然段切分，逐段合成；已存在的段跳过。
    segments = []
    for line_id, text, emotion, emotion_segments in lines:
        for seg_index, seg_text in enumerate(split_segments(text)):
            segment_emotion = emotion_segments[seg_index].get("emotion") if seg_index < len(emotion_segments) and isinstance(emotion_segments[seg_index], dict) else emotion
            segments.append((line_id, seg_index, seg_text, segment_emotion))

    pending = []
    for line_id, seg_index, seg_text, emotion in segments:
        instruction = DEFAULT_QWEN_INSTRUCTION if voice["provider"] == QWEN_TTS else None
        key = NarrationLineAudioKey(line_id, workspace_id, seg_text, voice["id"],
                                    voice["provider_voice_id"], voice["availability_revision"],
                                    voice["provider"], voice["model"], emotion, instruction, segment_index=seg_index)
        if existing.get((line_id, seg_index)) == audio_fingerprint(key, profile):
            continue
        try:
            audio = asyncio.run(synthesize_voice(speech, seg_text, voice["provider"],
                                                 voice["provider_voice_id"], voice["model"], emotion, instruction))
        except (TtsError, TimeoutError):
            continue
        pending.append((key, audio))

    generated = 0
    with request.app.state.session_factory() as db:
        reserve_sqlite_writer(db)
        for key, audio in pending:
            if store_line_audio(db, key, profile, audio):
                generated += 1
        db.commit()
    ready = len(existing) + generated
    return success(request, {"generated": ready, "total": len(segments), "new": generated},
                   headers=REDACT_HEADERS)


@router.post("/products/{fact_id}/narration-lines/{line_id}/audio")
def generate_line_audio(fact_id: str, line_id: str, payload: NarrationAudioGenerate, request: Request):
    """为单条已确认话术逐段生成音频，供前端顺序异步准备并显示单条进度。"""
    with request.app.state.session_factory() as read_db:
        principal = require_merchant(get_principal(request, read_db))
        fact = owned_row(read_db, ProductFact, fact_id, principal.workspace_id)
        authorized_room(read_db, fact.room_id, principal.workspace_id)
        line = read_db.scalar(select(NarrationLine).where(
            NarrationLine.id == line_id, NarrationLine.fact_id == fact.id,
            NarrationLine.status == "confirmed", NarrationLine.enabled.is_(True)))
        if line is None:
            raise ApiError(404, "narration_line_not_found", "未找到可生成音频的话术。")
        voice = _default_voice(read_db, fact.workspace_id)
        if voice is None:
            raise ApiError(503, "voice_unavailable", "工作区没有可用的默认音色，请先在直播配置选择音色")
        speech = TTSRouter.from_env()
        profile = speech.cache_profile
        segments = split_segments(line.text)
        cached_rows = read_db.execute(select(NarrationLineAudio.segment_index, NarrationLineAudio.cache_key).where(
            NarrationLineAudio.line_id == line.id)).all()
        cached = {index: cache_key for index, cache_key in cached_rows}
        emotion = line.emotion
        emotion_segments = line.emotion_segments or []
        workspace_id = fact.workspace_id
        line_voice = voice

    pending = []
    for seg_index, seg_text in enumerate(segments):
        instruction = DEFAULT_QWEN_INSTRUCTION if line_voice["provider"] == QWEN_TTS else None
        segment_emotion = emotion_segments[seg_index].get("emotion") if seg_index < len(emotion_segments) and isinstance(emotion_segments[seg_index], dict) else emotion
        key = NarrationLineAudioKey(line.id, workspace_id, seg_text, line_voice["id"],
                                    line_voice["provider_voice_id"], line_voice["availability_revision"],
                                    line_voice["provider"], line_voice["model"], segment_emotion, instruction,
                                    segment_index=seg_index)
        if not payload.force and cached.get(seg_index) == audio_fingerprint(key, profile):
            continue
        try:
            audio = asyncio.run(synthesize_voice(speech, seg_text, line_voice["provider"],
                                                 line_voice["provider_voice_id"], line_voice["model"],
                                                 segment_emotion, instruction))
        except (TtsError, TimeoutError):
            continue
        pending.append((key, audio))

    generated = 0
    with request.app.state.session_factory() as db:
        reserve_sqlite_writer(db)
        for key, audio in pending:
            if store_line_audio(db, key, profile, audio):
                generated += 1
        db.commit()
        ready = db.scalar(select(func.count(NarrationLineAudio.segment_index)).where(
            NarrationLineAudio.line_id == line_id)) or 0
    return success(request, {"line_id": line_id, "generated": ready,
                             "total": len(segments), "new": generated,
                             "audio_ready": ready >= len(segments) and len(segments) > 0},
                   headers=REDACT_HEADERS)
