from datetime import UTC, datetime, timedelta

from app import operations
from app.runtime_models import RuntimeWorker
from test_foundation import client
from test_operations import PATH, admin_token
from test_runtime import data, send
from test_worker import real_source_client


NOW = datetime(2026, 12, 1, 8, tzinfo=UTC)


def seconds(value):
    return timedelta(seconds=value)


def test_scoped_outbox_preserves_episode_and_fences_obsolete_claims(client, monkeypatch):
    from app.ops_alert_state import claim_alert, collect_active_alerts, delivery_snapshot, scan_alerts, settle_alert

    sessions = client.app.state.session_factory
    evidence = {"actual-scene-9": (4, NOW - seconds(1))}
    monkeypatch.setattr(operations, "operational_alerts", lambda db, now: (
        {}, (("reply_queue_backlog", len(evidence), evidence),),
    ))
    with sessions.begin() as db:
        db.add(RuntimeWorker(id="fresh-worker", started_at=NOW - seconds(2), seen_at=NOW,
                             tts_configured=True, model_configured=False))

    def scan(at):
        with sessions.begin() as db:
            scan_alerts(db, at)

    def claim(at):
        with sessions.begin() as db:
            return claim_alert(db, at)

    def settle(delivery, at, *, delivered):
        with sessions.begin() as db:
            return settle_alert(db, delivery, at, delivered=delivered)

    def snapshot(at):
        with sessions() as db:
            return delivery_snapshot(db, at, status="configured")

    with sessions() as db:
        assert collect_active_alerts(db, NOW) == [{
            "code": "reply_queue_backlog", "severity": "warning", "count": 4,
            "session_id": "actual-scene-9", "observed_at": (NOW - seconds(1)).isoformat(),
        }]
    scan(NOW)
    scan(NOW)
    first = claim(NOW)
    assert first and first.payload["event_id"] == first.event_id
    assert set(first.payload) == {"event_id", "code", "severity", "count", "session_id", "observed_at"}
    assert snapshot(NOW) == {"status": "configured", "pending": 1, "retrying": 0, "delivered": 0,
                             "last_attempt_at": NOW.isoformat(), "last_delivered_at": None}
    assert claim(NOW) is None
    assert settle(first, NOW + seconds(1), delivered=False)
    assert snapshot(NOW + seconds(1))["retrying"] == 1
    assert claim(NOW + seconds(5)) is None
    evidence["actual-scene-9"] = (5, NOW + seconds(4))
    scan(NOW + seconds(6))
    second = claim(NOW + seconds(6))
    assert second and second.claim_id != first.claim_id and second.payload == first.payload
    assert not settle(first, NOW + seconds(7), delivered=True)

    # A lost caller may resume work later. Only the replacement claim may record a result.
    renewed = claim(NOW + seconds(36))
    assert renewed and renewed.claim_id != second.claim_id and renewed.payload == first.payload
    assert not settle(second, NOW + seconds(37), delivered=True)
    with sessions.begin() as db:
        db.get(RuntimeWorker, "fresh-worker").seen_at = NOW + seconds(37)
    evidence.clear()
    scan(NOW + seconds(37))
    assert not settle(renewed, NOW + seconds(38), delivered=True)
    assert snapshot(NOW + seconds(37))["pending"] == snapshot(NOW + seconds(37))["retrying"] == 0

    evidence["actual-scene-9"] = (6, NOW + seconds(40))
    scan(NOW + seconds(40))
    reopened = claim(NOW + seconds(40))
    assert reopened and reopened.event_id != first.event_id and reopened.payload["count"] == 6
    assert settle(reopened, NOW + seconds(41), delivered=True)
    assert snapshot(NOW + seconds(41))["delivered"] == 1
    assert snapshot(NOW + seconds(41))["last_delivered_at"] == (NOW + seconds(41)).isoformat()
    evidence.clear()
    scan(NOW + seconds(42))
    assert snapshot(NOW + seconds(42))["delivered"] == 0
    assert snapshot(NOW + seconds(42))["last_delivered_at"] == (NOW + seconds(41)).isoformat()


def test_worker_outage_keeps_retrying_with_capped_delay(client):
    from app.ops_alert_state import claim_alert, delivery_snapshot, scan_alerts, settle_alert

    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        db.add(RuntimeWorker(id="future-worker", started_at=NOW + seconds(1), seen_at=NOW + seconds(1),
                             tts_configured=True, model_configured=False))
        db.add(RuntimeWorker(id="stopped-worker", started_at=NOW - seconds(2), seen_at=NOW, stopped_at=NOW,
                             tts_configured=True, model_configured=False))
    with sessions.begin() as db:
        scan_alerts(db, NOW)
    at = NOW
    event_id = None
    for delay in (5, 10, 20, 40, 80, 160, 300, 300):
        with sessions.begin() as db:
            delivery = claim_alert(db, at)
            assert delivery and delivery.payload["code"] == "worker_not_online"
            assert delivery.payload["severity"] == "error" and delivery.payload["session_id"] is None
            assert event_id in (None, delivery.event_id)
            event_id = delivery.event_id
        with sessions.begin() as db:
            assert settle_alert(db, delivery, at, delivered=False)
        with sessions.begin() as db:
            assert not claim_alert(db, at + seconds(delay - 1))
        at += seconds(delay)

    with sessions.begin() as db:
        last = claim_alert(db, at)
        assert last and last.event_id == event_id
    with sessions.begin() as db:
        assert settle_alert(db, last, at, delivered=True)
    with sessions.begin() as db:
        db.get(RuntimeWorker, "future-worker").seen_at = at
    with sessions.begin() as db:
        scan_alerts(db, at)
    purge_at = at + timedelta(days=8)
    with sessions.begin() as db:
        db.get(RuntimeWorker, "future-worker").seen_at = purge_at
    with sessions.begin() as db:
        scan_alerts(db, purge_at)
    with sessions() as db:
        assert delivery_snapshot(db, purge_at, status="configured") == {
            "status": "configured", "pending": 0, "retrying": 0, "delivered": 0,
            "last_attempt_at": None, "last_delivered_at": None,
        }


def test_operations_read_exposes_only_delivery_counts_and_config_status(real_source_client, monkeypatch):
    from app.ops_alert_state import OpsAlertEvent
    from sqlalchemy import func, select

    client = real_source_client
    admin = admin_token(client)
    monkeypatch.delenv("ZBZS_OPS_ALERT_WEBHOOK_TOKEN", raising=False)
    for endpoint, status in (("", "unconfigured"), ("http://invalid.example/private-route", "invalid"),
                             ("http://127.0.0.1:9/private-route", "configured")):
        monkeypatch.setenv("ZBZS_OPS_ALERT_WEBHOOK_URL", endpoint)
        response = send(client, "GET", PATH, admin)
        assert response.headers["Cache-Control"] == "private, no-store"
        assert data(response)["notification_delivery"] == {
            "status": status, "pending": 0, "retrying": 0, "delivered": 0,
            "last_attempt_at": None, "last_delivered_at": None,
        }
        assert "private-route" not in response.text
    with client.app.state.session_factory() as db:
        assert db.scalar(select(func.count()).select_from(OpsAlertEvent)) == 0
