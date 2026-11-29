"""Persistent notification episodes and fenced delivery claims."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import DateTime, Index, JSON, String, and_, delete, func, or_, select, text
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, as_utc, new_id, reserve_sqlite_writer
from .worker_health import fresh_worker_capabilities


CLAIM_TIMEOUT = timedelta(seconds=30)
RESOLVED_RETENTION = timedelta(days=7)
SCAN_LOCK_KEY = 0x5A425A53414C5254
OPEN_EPISODE = "resolved_at IS NULL"
READY_INDEX = "resolved_at IS NULL AND delivered_at IS NULL"


class OpsAlertEvent(Base):
    __tablename__ = "ops_alert_events"
    __table_args__ = (
        Index("uq_ops_alert_open_scope", "code", "scope_id", unique=True,
              sqlite_where=text(OPEN_EPISODE), postgresql_where=text(OPEN_EPISODE)),
        Index("ix_ops_alert_due", "next_attempt_at", "opened_at",
              sqlite_where=text(READY_INDEX), postgresql_where=text(READY_INDEX)),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    code: Mapped[str] = mapped_column(String(64))
    scope_id: Mapped[str] = mapped_column(String(36))
    payload: Mapped[dict] = mapped_column(JSON)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(default=0)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_id: Mapped[str | None] = mapped_column(String(36))
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@dataclass(frozen=True, slots=True)
class AlertDelivery:
    event_id: str
    claim_id: str
    payload: dict


def collect_active_alerts(db: Session, now: datetime) -> list[dict]:
    # Use the same scene predicates as the admin dashboard, including scenes outside its preview limit.
    from .operations import operational_alerts

    online, _ = fresh_worker_capabilities(db, now)
    _, groups = operational_alerts(db, now)
    findings = [{"code": code, "severity": "warning", "session_id": session_id,
                 "count": count, "observed_at": as_utc(observed_at).isoformat()}
                for code, _, scenes in groups for session_id, (count, observed_at) in scenes.items()]
    if not online:
        findings.append({"code": "worker_not_online", "severity": "error", "session_id": None,
                         "count": 1, "observed_at": as_utc(now).isoformat()})
    return sorted(findings, key=lambda finding: (finding["code"], finding["session_id"] or ""))


def scan_alerts(db: Session, now: datetime) -> None:
    """Reconcile open episodes in the caller's transaction, before any delivery."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(select(func.pg_advisory_xact_lock(SCAN_LOCK_KEY)))
    else:
        reserve_sqlite_writer(db)

    findings = {(finding["code"], finding["session_id"] or ""): finding
                for finding in collect_active_alerts(db, now)}
    opened = db.scalars(select(OpsAlertEvent).where(OpsAlertEvent.resolved_at.is_(None)))
    for event in opened:
        if findings.pop((event.code, event.scope_id), None) is None:
            event.resolved_at = now
            event.claim_id = None
            event.claim_expires_at = None
    for (code, scope_id), finding in findings.items():
        event_id = new_id()
        db.add(OpsAlertEvent(id=event_id, code=code, scope_id=scope_id, opened_at=now, next_attempt_at=now,
                             payload={"event_id": event_id, **finding}))
    db.execute(delete(OpsAlertEvent).where(OpsAlertEvent.resolved_at < now - RESOLVED_RETENTION))


def claim_alert(db: Session, now: datetime) -> AlertDelivery | None:
    """Claim one attempt and commit before using its payload for delivery."""
    reserve_sqlite_writer(db)
    event = db.scalar(select(OpsAlertEvent).where(
        OpsAlertEvent.resolved_at.is_(None), OpsAlertEvent.delivered_at.is_(None),
        OpsAlertEvent.next_attempt_at <= now,
        or_(OpsAlertEvent.claim_expires_at.is_(None), OpsAlertEvent.claim_expires_at <= now),
    ).order_by(OpsAlertEvent.next_attempt_at, OpsAlertEvent.opened_at, OpsAlertEvent.id).limit(1)
        .with_for_update(skip_locked=True))
    if event is None:
        return None
    claim_id = new_id()
    event.claim_id = claim_id
    event.claim_expires_at = now + CLAIM_TIMEOUT
    event.attempts += 1
    event.last_attempt_at = now
    return AlertDelivery(event.id, claim_id, dict(event.payload))


def settle_alert(db: Session, delivery: AlertDelivery, now: datetime, *, delivered: bool) -> bool:
    reserve_sqlite_writer(db)
    event = db.scalar(select(OpsAlertEvent).where(
        OpsAlertEvent.id == delivery.event_id, OpsAlertEvent.claim_id == delivery.claim_id,
        OpsAlertEvent.resolved_at.is_(None), OpsAlertEvent.delivered_at.is_(None),
        OpsAlertEvent.claim_expires_at > now,
    ).with_for_update())
    if event is None:
        return False
    event.claim_id = None
    event.claim_expires_at = None
    if delivered:
        event.delivered_at = now
    else:
        delay = min(300, 5 * (2 ** min(event.attempts - 1, 6)))
        event.next_attempt_at = now + timedelta(seconds=delay)
    return True


def delivery_snapshot(db: Session, now: datetime, *, status: str) -> dict:
    opened = OpsAlertEvent.resolved_at.is_(None)
    undelivered = OpsAlertEvent.delivered_at.is_(None)
    retrying = or_(OpsAlertEvent.attempts > 1, and_(OpsAlertEvent.attempts == 1, or_(
        OpsAlertEvent.claim_expires_at.is_(None), OpsAlertEvent.claim_expires_at <= now,
    )))
    pending, retries, delivered, last_attempt, last_delivery = db.execute(select(
        func.count().filter(opened, undelivered, ~retrying),
        func.count().filter(opened, undelivered, retrying),
        func.count().filter(opened, ~undelivered),
        func.max(OpsAlertEvent.last_attempt_at), func.max(OpsAlertEvent.delivered_at),
    )).one()
    return {"status": status, "pending": pending, "retrying": retries, "delivered": delivered,
            "last_attempt_at": as_utc(last_attempt).isoformat() if last_attempt else None,
            "last_delivered_at": as_utc(last_delivery).isoformat() if last_delivery else None}
