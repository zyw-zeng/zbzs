from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class ListenerCheck(Base):
    __tablename__ = "listener_checks"
    __table_args__ = (
        CheckConstraint("result IN ('audible', 'partial', 'not_audible')", name="ck_listener_check_result"),
        CheckConstraint("delay_ms IS NULL OR (delay_ms >= 0 AND result != 'not_audible')", name="ck_listener_check_delay"),
        Index("ix_listener_checks_task_observation", "task_id", "observed_at", "recorded_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("playback_tasks.id"))
    recorded_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    result: Mapped[str] = mapped_column(String(16))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    delay_ms: Mapped[int | None] = mapped_column(Integer)
    device_label: Mapped[str | None] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(String(240))
