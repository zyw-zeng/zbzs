from datetime import UTC, datetime, time, timedelta

import pytest
from sqlalchemy import select

from app.models import Entitlement, Membership, User, Workspace
from app.runtime_reports import account_status_counts
from test_foundation import client


NOW = datetime(2026, 12, 1, 0, tzinfo=UTC)
SCHEDULE = time(8, 0)


def merchant(db, name, cutoff, *, disabled=False):
    user = User(username=name, password_hash="inert-test-value", role="merchant")
    db.add(user)
    db.flush()
    return membership(db, user, name, cutoff, disabled=disabled)


def membership(db, user, name, cutoff, *, disabled=False):
    workspace = Workspace(id=name, name=f"private-{name}")
    db.add(workspace)
    db.flush()
    db.add_all([
        Membership(workspace_id=workspace.id, user_id=user.id),
        Entitlement(workspace_id=workspace.id, valid_until=cutoff, disabled_at=NOW if disabled else None),
    ])
    return user, workspace.id


def test_renewal_reminder_uses_beijing_day_and_existing_due_count(client):
    from app.ops_alert_state import (RENEWAL_REMINDER_CODE, OpsAlertEvent, claim_alert, count_due_renewals,
                                     delivery_snapshot, scan_alerts, settle_alert)

    sessions = client.app.state.session_factory
    last_due_cutoff = datetime(2026, 12, 15, 16, tzinfo=UTC)
    with sessions.begin() as db:
        user, _ = merchant(db, "due-owner", last_due_cutoff)
        membership(db, user, "z-historical-owner", NOW + timedelta(days=1))
        merchant(db, "disabled-owner", NOW + timedelta(days=1), disabled=True)
        merchant(db, "expired-owner", NOW)
        merchant(db, "later-owner", last_due_cutoff + timedelta(seconds=1))
    with sessions() as db:
        assert count_due_renewals(db, NOW) == account_status_counts(db, NOW, None)["due_soon"] == 1

    def scan(at, *, renewal_time=SCHEDULE, operations=False):
        with sessions.begin() as db:
            scan_alerts(db, at, include_operations=operations, renewal_time=renewal_time)

    def claim(at, *, renewals=True, operations=False):
        with sessions.begin() as db:
            return claim_alert(db, at, include_operations=operations, include_renewals=renewals)

    def settle(delivery, at, *, delivered):
        with sessions.begin() as db:
            return settle_alert(db, delivery, at, delivered=delivered)

    def snapshot(at):
        with sessions() as db:
            return delivery_snapshot(db, at, status="configured", include_operations=False, include_renewals=True)

    scan(NOW - timedelta(seconds=1))
    assert claim(NOW - timedelta(seconds=1)) is None
    scan(NOW)
    scan(NOW)
    scan(NOW, renewal_time=None, operations=True)
    operations_alert = claim(NOW, renewals=False, operations=True)
    assert operations_alert and operations_alert.payload["code"] == "worker_not_online"
    assert settle(operations_alert, NOW, delivered=True)
    first = claim(NOW)
    assert first and first.payload == {
        "event_id": first.event_id, "code": RENEWAL_REMINDER_CODE, "severity": "warning", "session_id": None,
        "count": 1, "observed_at": NOW.isoformat(),
    }
    assert settle(first, NOW, delivered=False)
    assert snapshot(NOW)["retrying"] == 1
    # Resuming a paused schedule uses the original event and the original payload.
    before_midnight = NOW + timedelta(hours=16, seconds=-1)
    scan(before_midnight, renewal_time=None, operations=True)
    scan(before_midnight)
    retry = claim(before_midnight)
    assert retry and retry.payload == first.payload and retry.claim_id != first.claim_id

    midnight = before_midnight + timedelta(seconds=1)
    assert claim(midnight) is None
    assert not settle(retry, midnight, delivered=True)
    assert snapshot(midnight) == {
        "status": "configured", "pending": 0, "retrying": 0, "delivered": 0,
        "last_attempt_at": before_midnight.isoformat(), "last_delivered_at": None,
    }
    with sessions() as db:
        assert delivery_snapshot(db, midnight, status="configured")["last_attempt_at"] == NOW.isoformat()
    scan(midnight)
    sunrise = NOW + timedelta(days=1)
    scan(sunrise)
    current = claim(sunrise)
    assert current and current.event_id != first.event_id
    assert settle(current, sunrise, delivered=True)
    assert snapshot(sunrise)["delivered"] == 1
    scan(sunrise + timedelta(seconds=1))
    assert claim(sunrise + timedelta(seconds=1)) is None
    with sessions() as db:
        dates = db.scalars(select(OpsAlertEvent.scope_id).where(OpsAlertEvent.code == RENEWAL_REMINDER_CODE)
                           .order_by(OpsAlertEvent.scope_id)).all()
        assert dates == ["2026-12-01", "2026-12-02"]
        snapshot_all = delivery_snapshot(db, sunrise, status="configured", include_renewals=True)
        assert snapshot_all["delivered"] == 2


@pytest.mark.parametrize("cancel_on", ("scan", "claim"))
def test_paid_renewal_cancels_pending_retry_and_does_not_reopen_same_day(client, cancel_on):
    from app.ops_alert_state import RENEWAL_REMINDER_CODE, OpsAlertEvent, claim_alert, scan_alerts, settle_alert

    sessions = client.app.state.session_factory

    def scan(at, *, source_only=False):
        with sessions.begin() as db:
            scan_alerts(db, at, include_operations=source_only, renewal_time=None if source_only else SCHEDULE)

    def claim(at):
        with sessions.begin() as db:
            return claim_alert(db, at, include_operations=False, include_renewals=True)

    scan(NOW)
    assert claim(NOW) is None
    with sessions.begin() as db:
        _, workspace = merchant(db, "merchant-before-renewal", NOW + timedelta(days=1))
    minute = NOW + timedelta(minutes=1)
    scan(minute)
    first = claim(minute)
    assert first and first.payload["count"] == 1
    with sessions.begin() as db:
        assert settle_alert(db, first, minute, delivered=False)
        db.get(Entitlement, workspace).valid_until = NOW + timedelta(days=90)

    now = minute + timedelta(seconds=5)
    scan(now, source_only=True)
    with sessions() as db:
        assert db.get(OpsAlertEvent, first.event_id).resolved_at is None
    if cancel_on == "scan":
        scan(now)
        with sessions() as db:
            assert db.get(OpsAlertEvent, first.event_id).resolved_at is not None
    assert claim(now) is None
    with sessions.begin() as db:
        assert db.get(OpsAlertEvent, first.event_id).resolved_at is not None
        db.get(Entitlement, workspace).valid_until = NOW + timedelta(days=1)
    scan(now)
    assert claim(now) is None
    with sessions() as db:
        rows = db.scalars(select(OpsAlertEvent).where(OpsAlertEvent.code == RENEWAL_REMINDER_CODE)).all()
        assert len(rows) == 1 and rows[0].id == first.event_id
