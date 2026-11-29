from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, new_id, utc_now


class NarrationScript(Base):
    __tablename__ = "narration_scripts"
    __table_args__ = (
        UniqueConstraint("workspace_id", "room_id", name="uq_narration_script_room"),
        CheckConstraint("interval_seconds BETWEEN 0 AND 3600", name="ck_narration_script_interval"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    room_id: Mapped[str] = mapped_column(ForeignKey("live_rooms.id"))
    label: Mapped[str] = mapped_column(String(80))
    lines: Mapped[list[str]] = mapped_column(JSON)
    interval_seconds: Mapped[int]
    playback_window: Mapped[dict[str, str] | None] = mapped_column(JSON(none_as_null=True))
    draft_revision: Mapped[int] = mapped_column(default=1)
    published_revision: Mapped[int | None]
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    representation_revision: Mapped[int] = mapped_column(default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class NarrationVersion(Base):
    __tablename__ = "narration_versions"
    __table_args__ = (
        UniqueConstraint("script_id", "revision", name="uq_narration_version_revision"),
        CheckConstraint("interval_seconds BETWEEN 0 AND 3600", name="ck_narration_version_interval"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    script_id: Mapped[str] = mapped_column(ForeignKey("narration_scripts.id"))
    revision: Mapped[int]
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    room_id: Mapped[str] = mapped_column(ForeignKey("live_rooms.id"))
    label: Mapped[str] = mapped_column(String(80))
    lines: Mapped[list[str]] = mapped_column(JSON)
    interval_seconds: Mapped[int]
    playback_window: Mapped[dict[str, str] | None] = mapped_column(JSON(none_as_null=True))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
