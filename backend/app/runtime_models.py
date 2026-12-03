from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint, and_, false, text
from sqlalchemy.ext.hybrid import hybrid_method
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .runtime_contracts import SIGNAL_TIMEOUT, utc


class LiveSession(Base):
    __tablename__ = "live_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    room_id: Mapped[str] = mapped_column(ForeignKey("live_rooms.id"))
    device_id: Mapped[str] = mapped_column(ForeignKey("live_devices.id"))
    room_label: Mapped[str] = mapped_column(String(120))
    platform_room_key: Mapped[str] = mapped_column(String(128))
    platform_session_id: Mapped[str | None] = mapped_column(String(128))
    source: Mapped[str] = mapped_column(String(24))
    source_owner: Mapped[str | None] = mapped_column(String(36))
    source_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    controller_session_id: Mapped[str] = mapped_column(ForeignKey("auth_sessions.id"))
    mode: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(24))
    status_reason_code: Mapped[str | None] = mapped_column(String(64))
    generation: Mapped[int] = mapped_column(Integer, default=0)
    lease_id: Mapped[str | None] = mapped_column(String(36))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    transfer_ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stop_confirmation: Mapped[str | None] = mapped_column(String(32))
    narration_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    narration_position: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    narration_publication: Mapped[str | None] = mapped_column(String(120))
    narration_segment: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    narration_next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


occupied = text("status IN ('starting', 'active', 'paused', 'stopping')")
Index("uq_live_session_device_active", LiveSession.device_id, unique=True, sqlite_where=occupied, postgresql_where=occupied)
Index("uq_live_session_room_active", LiveSession.platform_room_key, unique=True, sqlite_where=occupied, postgresql_where=occupied)
Index("ix_live_session_workspace_start", LiveSession.workspace_id, LiveSession.started_at)


class DeviceSignal(Base):
    __tablename__ = "runtime_device_signals"
    device_id: Mapped[str] = mapped_column(ForeignKey("live_devices.id"), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    connection_id: Mapped[str] = mapped_column(String(36))
    usb_ready: Mapped[bool] = mapped_column(Boolean, default=False)
    route: Mapped[str | None] = mapped_column(String(100))
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    send_sequence: Mapped[int] = mapped_column(Integer, default=0)

    @hybrid_method
    def is_fresh(self, now: datetime) -> bool:
        return bool(self.connection_id) and now - SIGNAL_TIMEOUT < utc(self.seen_at) <= now

    @is_fresh.expression
    def is_fresh(cls, now: datetime):
        return and_(cls.connection_id != "", cls.seen_at > now - SIGNAL_TIMEOUT, cls.seen_at <= now)


class RuntimeRequest(Base):
    __tablename__ = "runtime_requests"
    __table_args__ = (UniqueConstraint("user_id", "operation", "key", name="uq_runtime_request_actor_operation_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    operation: Mapped[str] = mapped_column(String(100))
    key: Mapped[str] = mapped_column(String(128))
    digest: Mapped[str] = mapped_column(String(64))
    resource_id: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CommentEvent(Base):
    __tablename__ = "comment_events"
    __table_args__ = (
        UniqueConstraint("session_id", "source", "source_message_id", name="uq_comment_source_message"),
        Index("ix_comment_model_pending", "decision", "model_deadline"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("live_sessions.id"), index=True)
    text: Mapped[str] = mapped_column(String(400))
    source: Mapped[str] = mapped_column(String(24))
    source_message_id: Mapped[str | None] = mapped_column(String(128))
    source_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decision: Mapped[str] = mapped_column(String(32))
    reply_action: Mapped[str | None] = mapped_column(String(12))
    reason_code: Mapped[str | None] = mapped_column(String(40))
    evidence: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    reply_policy_version: Mapped[int | None] = mapped_column(Integer)
    model_generation: Mapped[int | None] = mapped_column(Integer)
    model_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    model_owner: Mapped[str | None] = mapped_column(String(36))
    model_epoch: Mapped[int | None] = mapped_column(Integer)


class PlaybackTask(Base):
    __tablename__ = "playback_tasks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("live_sessions.id"), index=True)
    comment_id: Mapped[str] = mapped_column(ForeignKey("comment_events.id"), unique=True)
    delivery_device_id: Mapped[str | None] = mapped_column(
        ForeignKey("live_devices.id", name="fk_playback_tasks_delivery_device_id")
    )
    generation: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(24), default="reply")
    status: Mapped[str] = mapped_column(String(24), default="ready")
    answer: Mapped[str] = mapped_column(Text)
    faq_revision: Mapped[int] = mapped_column(Integer)
    config_revision: Mapped[int] = mapped_column(Integer)
    voice_profile_id: Mapped[str | None] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    audio_sha256: Mapped[str] = mapped_column(String(64))
    audio_size: Mapped[int] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer)
    generation_worker: Mapped[str | None] = mapped_column(String(36))
    generation_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    generation_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    audio_ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PlaybackReceipt(Base):
    __tablename__ = "playback_receipts"
    __table_args__ = (UniqueConstraint("task_id", "device_id", "ack_seq", name="uq_playback_receipt_sequence"),)
    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("playback_tasks.id"), index=True)
    device_id: Mapped[str] = mapped_column(ForeignKey("live_devices.id"))
    ack_seq: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))


class LiveIncident(Base):
    __tablename__ = "live_incidents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("live_sessions.id"), index=True)
    code: Mapped[str] = mapped_column(String(64))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class RuntimeWorker(Base):
    __tablename__ = "runtime_workers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tts_configured: Mapped[bool] = mapped_column(Boolean)
    model_configured: Mapped[bool] = mapped_column(Boolean)
