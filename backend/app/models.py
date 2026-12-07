from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, JSON, String, Text, UniqueConstraint, and_, or_, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, new_id, utc_now


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(32))
    credential_version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Membership(Base):
    __tablename__ = "workspace_memberships"

    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True, index=True)
    role: Mapped[str] = mapped_column(String(32), default="owner")


class Entitlement(Base):
    __tablename__ = "workspace_entitlements"

    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(default=1)


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    workspace_id: Mapped[str | None] = mapped_column(ForeignKey("workspaces.id"))
    audience: Mapped[str] = mapped_column(String(24))
    credential_version: Mapped[int]
    refresh_digest: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    refresh_deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RoomGrant(Base):
    __tablename__ = "room_grants"
    __table_args__ = (UniqueConstraint("workspace_id", "platform", "room_key"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    room_key: Mapped[str] = mapped_column(String(100))
    platform: Mapped[str] = mapped_column(String(30), default="douyin")
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    allow_playback: Mapped[bool] = mapped_column(default=False)
    allow_model: Mapped[bool] = mapped_column(default=False, server_default="0")
    revision: Mapped[int] = mapped_column(default=1, server_default="1")


class Room(Base):
    __tablename__ = "live_rooms"
    __table_args__ = (UniqueConstraint("workspace_id", "platform", "room_key"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    room_key: Mapped[str] = mapped_column(String(100))
    label: Mapped[str] = mapped_column(String(100))
    platform: Mapped[str] = mapped_column(String(30), default="douyin")


def active_room_grant_filter(now: datetime):
    return and_(RoomGrant.revoked_at.is_(None), or_(RoomGrant.valid_until.is_(None), RoomGrant.valid_until > now))


def get_active_room_grant(db: Session, workspace_id: str, room_key: str,
                          platform: str = "douyin", now: datetime | None = None) -> RoomGrant | None:
    return db.scalar(select(RoomGrant).where(
        RoomGrant.workspace_id == workspace_id,
        RoomGrant.room_key == room_key,
        RoomGrant.platform == platform,
        active_room_grant_filter(now or utc_now()),
    ))


class VoiceProfile(Base):
    __tablename__ = "voice_profiles"
    __table_args__ = (UniqueConstraint("workspace_id", "provider_voice_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    label: Mapped[str] = mapped_column(String(100))
    provider_voice_id: Mapped[str] = mapped_column(String(100))
    provider: Mapped[str] = mapped_column(String(24), default="minimax", server_default="minimax")
    model: Mapped[str | None] = mapped_column(String(80))
    enabled: Mapped[bool] = mapped_column(default=True)
    availability_revision: Mapped[int] = mapped_column(default=1, server_default="1")


class WorkspaceSettings(Base):
    __tablename__ = "live_settings"

    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    default_room_id: Mapped[str | None] = mapped_column(ForeignKey("live_rooms.id"))
    # 多态引用：既可能是旧 per-workspace VoiceProfile.id，也可能是下发的全局 VoicePool.id。
    voice_profile_id: Mapped[str | None] = mapped_column(String(36))
    reply_model_mode: Mapped[str] = mapped_column(String(12), default="off", server_default="off")
    reply_model_epoch: Mapped[int] = mapped_column(default=0, server_default="0")
    agent_provider: Mapped[str] = mapped_column(String(20), default="none", server_default="none")
    agent_app_id: Mapped[str | None] = mapped_column(String(100))
    agent_fallback_mode: Mapped[str] = mapped_column(String(20), default="faq", server_default="faq")
    revision: Mapped[int] = mapped_column(default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Faq(Base):
    __tablename__ = "faqs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    room_id: Mapped[str] = mapped_column(ForeignKey("live_rooms.id"))
    question: Mapped[str] = mapped_column(String(200))
    answer: Mapped[str] = mapped_column(Text)
    draft_revision: Mapped[int] = mapped_column(default=1)
    published_revision: Mapped[int | None]
    publication_epoch: Mapped[int] = mapped_column(default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FaqVersion(Base):
    __tablename__ = "faq_versions"
    __table_args__ = (UniqueConstraint("faq_id", "revision"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    faq_id: Mapped[str] = mapped_column(ForeignKey("faqs.id"))
    revision: Mapped[int]
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    room_id: Mapped[str] = mapped_column(ForeignKey("live_rooms.id"))
    question: Mapped[str] = mapped_column(String(200))
    answer: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Installation(Base):
    __tablename__ = "live_devices"
    __table_args__ = (UniqueConstraint("workspace_id", "installation_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    installation_id: Mapped[str] = mapped_column(String(120))
    label: Mapped[str] = mapped_column(String(120))
    credential_version: Mapped[int] = mapped_column(default=1)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    target_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    action: Mapped[str] = mapped_column(String(48))
    reason: Mapped[str | None] = mapped_column(String(400))
    request_id: Mapped[str] = mapped_column(String(64))
    changes: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("actor_id", "audience", "operation", "key"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    audience: Mapped[str] = mapped_column(String(24))
    operation: Mapped[str] = mapped_column(String(160))
    key: Mapped[str] = mapped_column(String(120))
    digest: Mapped[str] = mapped_column(String(64))
    status: Mapped[int]
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Model(Base):
    """全局大模型（管理员维护，商户按需绑定）。生成式回复 + 话术生成。"""

    __tablename__ = "models"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(100))
    provider: Mapped[str] = mapped_column(String(24), default="bailian", server_default="bailian")
    model: Mapped[str] = mapped_column(String(100), unique=True)
    enabled: Mapped[bool] = mapped_column(default=True)
    revision: Mapped[int] = mapped_column(default=1)


class WorkspaceModel(Base):
    """工作区到全局大模型的绑定（每个工作区最多绑定一条）。"""

    __tablename__ = "workspace_models"

    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    model_id: Mapped[str] = mapped_column(ForeignKey("models.id"))


class VoicePool(Base):
    """全局音色池，供管理员维护、商户按需分配。"""

    __tablename__ = "voice_pool"
    __table_args__ = (UniqueConstraint("provider_voice_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    provider: Mapped[str] = mapped_column(String(24), default="minimax", server_default="minimax")
    provider_voice_id: Mapped[str] = mapped_column(String(100))
    label: Mapped[str] = mapped_column(String(100))
    model: Mapped[str | None] = mapped_column(String(80))
    enabled: Mapped[bool] = mapped_column(default=True)
    availability_revision: Mapped[int] = mapped_column(default=1)


class WorkspaceVoiceAssignment(Base):
    """工作区到全局音色池的分配（勾选可用音色）。"""

    __tablename__ = "workspace_voice_assignments"
    __table_args__ = (UniqueConstraint("workspace_id", "voice_pool_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    voice_pool_id: Mapped[str] = mapped_column(ForeignKey("voice_pool.id"))


class FallbackReply(Base):
    """工作区级兜底话术：决策为 fallback 时播报的预审通用话术。"""

    __tablename__ = "fallback_replies"

    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    text: Mapped[str] = mapped_column(Text, default="")
    published: Mapped[bool] = mapped_column(default=False)
    revision: Mapped[int] = mapped_column(default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    fallback_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NarrationLine(Base):
    """商品发布后生成的完整直播话术（1~50 条，逐条确认，不限字数）。"""

    __tablename__ = "narration_lines"
    __table_args__ = (UniqueConstraint("workspace_id", "fact_id", "position"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    fact_id: Mapped[str] = mapped_column(ForeignKey("product_facts.id"), index=True)
    position: Mapped[int] = mapped_column()
    text: Mapped[str] = mapped_column(Text)
    angle: Mapped[str | None] = mapped_column(String(80))
    emotion: Mapped[str | None] = mapped_column(String(24))
    emotion_segments: Mapped[list | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="draft", server_default="draft")
    enabled: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ProviderConfig(Base):
    """TTS 供应商的 API Key / 端点 / 模型配置，可在管理端随时更换。"""

    __tablename__ = "provider_configs"

    provider: Mapped[str] = mapped_column(String(24), primary_key=True)
    api_key: Mapped[str] = mapped_column(Text, default="")
    endpoint: Mapped[str] = mapped_column(String(300), default="")
    model: Mapped[str] = mapped_column(String(80), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
