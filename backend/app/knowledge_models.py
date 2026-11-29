from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, new_id, utc_now


class ProductFact(Base):
    __tablename__ = "product_facts"
    __table_args__ = (
        Index("ix_product_facts_workspace_room_id", "workspace_id", "room_id", "id"),
        CheckConstraint("length(answer) BETWEEN 1 AND 56", name="ck_product_facts_answer_length"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    room_id: Mapped[str] = mapped_column(ForeignKey("live_rooms.id"))
    product: Mapped[str] = mapped_column(String(80))
    topic: Mapped[str] = mapped_column(String(80))
    keywords: Mapped[list[str]] = mapped_column(JSON)
    answer: Mapped[str] = mapped_column(String(56))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    draft_revision: Mapped[int] = mapped_column(default=1)
    published_revision: Mapped[int | None]
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    representation_revision: Mapped[int] = mapped_column(default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ProductFactVersion(Base):
    __tablename__ = "product_fact_versions"
    __table_args__ = (
        UniqueConstraint("fact_id", "revision"),
        CheckConstraint("length(answer) BETWEEN 1 AND 56", name="ck_product_fact_versions_answer_length"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    fact_id: Mapped[str] = mapped_column(ForeignKey("product_facts.id"))
    revision: Mapped[int]
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    room_id: Mapped[str] = mapped_column(ForeignKey("live_rooms.id"))
    product: Mapped[str] = mapped_column(String(80))
    topic: Mapped[str] = mapped_column(String(80))
    keywords: Mapped[list[str]] = mapped_column(JSON)
    answer: Mapped[str] = mapped_column(String(56))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
