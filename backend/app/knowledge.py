from datetime import datetime
from unicodedata import normalize

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, Field, field_validator
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from .accounts import Input, REDACT_HEADERS
from .contracts import ApiError, success
from .db import as_utc, get_db, iso, utc_now
from .knowledge_models import ProductFact, ProductFactVersion
from .merchant import authorized_room, owned_row
from .models import Room
from .mutations import idempotent, require_etag
from .security import Principal, require_merchant


router = APIRouter()


class FactFields(Input):
    product: str | None = Field(default=None, min_length=1, max_length=80)
    topic: str | None = Field(default=None, min_length=1, max_length=80)
    keywords: list[str] | None = Field(default=None, min_length=1, max_length=20)
    answer: str | None = Field(default=None, min_length=1, max_length=56)
    expires_at: AwareDatetime | None = None

    @field_validator("keywords")
    @classmethod
    def clean_keywords(cls, items: list[str] | None) -> list[str] | None:
        if items is None:
            return None
        seen = set()
        cleaned = []
        for item in items:
            keyword = " ".join(normalize("NFKC", item).split())
            if not keyword:
                continue
            if len(keyword) > 48 or not keyword.isprintable():
                raise ValueError("每个关键词须为 1 至 48 个可见字符")
            key = keyword.casefold()
            if key not in seen:
                seen.add(key)
                cleaned.append(keyword)
        if not cleaned:
            raise ValueError("请至少提供一个有效关键词")
        return cleaned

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
    topic: str = Field(min_length=1, max_length=80)
    keywords: list[str] = Field(min_length=1, max_length=20)
    answer: str = Field(min_length=1, max_length=56)


def fact_data(fact: ProductFact, published_expires_at: datetime | None = None) -> dict:
    return {
        "id": fact.id, "room_id": fact.room_id, "product": fact.product, "topic": fact.topic,
        "keywords": fact.keywords, "answer": fact.answer, "expires_at": iso(fact.expires_at),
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


@router.get("/knowledge")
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
    return success(request, {"items": [fact_data(fact, expires) for fact, expires in rows[:limit]],
                             "next_cursor": rows[limit - 1][0].id if len(rows) > limit else None},
                   headers=REDACT_HEADERS)


@router.post("/knowledge")
def create_fact(payload: CreateFact, request: Request, principal: Principal = Depends(require_merchant),
                db: Session = Depends(get_db)):
    def mutate():
        authorized_room(db, payload.room_id, principal.workspace_id)
        fact = ProductFact(workspace_id=principal.workspace_id, **payload.model_dump())
        db.add(fact)
        db.flush()
        return 201, fact_data(fact), fact_headers(fact)

    return idempotent(request, db, principal, "merchant.create_knowledge", payload.model_dump(mode="json"), mutate)


@router.get("/knowledge/{fact_id}")
def get_fact(fact_id: str, request: Request, principal: Principal = Depends(require_merchant),
             db: Session = Depends(get_db)):
    fact = owned_row(db, ProductFact, fact_id, principal.workspace_id)
    return success(request, fact_data(fact, published_expiry(db, fact)), headers=fact_headers(fact))


@router.patch("/knowledge/{fact_id}")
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


@router.post("/knowledge/{fact_id}/publish")
def publish_fact(fact_id: str, request: Request, principal: Principal = Depends(require_merchant),
                 db: Session = Depends(get_db)):
    def mutate():
        fact = owned_row(db, ProductFact, fact_id, principal.workspace_id, lock=True)
        check_version(request, fact)
        authorized_room(db, fact.room_id, principal.workspace_id)
        now = utc_now()
        if fact.expires_at is not None and as_utc(fact.expires_at) <= now:
            raise ApiError(422, "knowledge_expired", "请为待发布的商品事实使用未来到期时间")
        version = fact_version(db, fact, fact.draft_revision)
        if version is None:
            version = ProductFactVersion(fact_id=fact.id, revision=fact.draft_revision, workspace_id=fact.workspace_id,
                                         room_id=fact.room_id, product=fact.product, topic=fact.topic,
                                         keywords=list(fact.keywords), answer=fact.answer, expires_at=fact.expires_at,
                                         published_at=now)
            db.add(version)
        if fact.published_revision != fact.draft_revision:
            fact.published_revision = fact.draft_revision
            fact.published_at = now
            fact.updated_at = now
            fact.representation_revision += 1
        return 200, fact_data(fact, version.expires_at), fact_headers(fact)

    return idempotent(request, db, principal, f"merchant.publish_knowledge.{fact_id}",
                      {"if_match": request.headers.get("if-match")}, mutate)


@router.post("/knowledge/{fact_id}/withdraw")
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
