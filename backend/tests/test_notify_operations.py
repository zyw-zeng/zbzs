import asyncio
import json
import subprocess
import sys
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import sleep

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app import notify_operations
from app.models import Entitlement
from app.ops_alert_config import load_alert_webhook
from app.ops_alert_state import AlertDelivery, OpsAlertEvent, scan_alerts
from test_operations import admin_token
from test_runtime import data, send
from test_worker import real_source_client


URL = "ZBZS_OPS_ALERT_WEBHOOK_URL"
TOKEN = "ZBZS_OPS_ALERT_WEBHOOK_TOKEN"
RENEWAL_TIME = "ZBZS_OPS_RENEWAL_REMINDER_TIME"


@contextmanager
def local_receiver(*statuses, slow_first=False):
    received = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, self.headers.get("Authorization"), self.headers.get("Idempotency-Key"), payload))
            status = statuses[len(received) - 1] if len(received) <= len(statuses) else 204
            if slow_first and len(received) == 1:
                try:
                    self.wfile.write(b"HTTP/1.0 204 No Content\r\n")
                    for _ in range(10):
                        sleep(0.09)
                        self.wfile.write(b"X-Slow: progress\r\n")
                    self.wfile.write(b"\r\n")
                except OSError:
                    pass
                return
            self.send_response(status)
            if status == 307:
                self.send_header("Location", "/unexpected-forward")
            self.end_headers()

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as receiver:
        listener = Thread(target=receiver.serve_forever, daemon=True)
        listener.start()
        try:
            yield f"http://127.0.0.1:{receiver.server_port}/alerts", received
        finally:
            receiver.shutdown()
            listener.join(3)


def test_real_http_failure_retries_same_event_without_following_redirect(real_source_client, tmp_path, monkeypatch, capsys):
    database_url = real_source_client.app.state.engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("ZBZS_DATABASE_URL", database_url)
    monkeypatch.setenv("ZBZS_DEV_MODE", "1")
    monkeypatch.setenv("ZBZS_FIXTURE_SOURCE", "0")
    monkeypatch.delenv(RENEWAL_TIME, raising=False)
    now = datetime(2026, 12, 1, 9, tzinfo=UTC)
    monkeypatch.setattr(notify_operations, "utc_now", lambda: now)

    with local_receiver(307, 204) as (url, received):
        monkeypatch.setenv(URL, url)
        monkeypatch.setenv(TOKEN, "only-local-receiver")
        profile = tmp_path / "notifier.env"
        profile.write_text(f"ZBZS_DATABASE_URL={database_url}\n{URL}={url}\n", encoding="utf-8")
        preview = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-m", "app.launch", "--env-file", str(profile),
             "run", "notify_operations"], capture_output=True, text=True, encoding="utf-8", timeout=15, check=True,
        )
        assert json.loads(preview.stdout) == {"mode": "preview", "alerts": {"worker_not_online": 1}}
        assert not received
        with real_source_client.app.state.session_factory() as db:
            assert db.scalar(select(func.count()).select_from(OpsAlertEvent)) == 0

        assert notify_operations.main(["--deliver"]) == 1
        assert json.loads(capsys.readouterr().out) == {
            "mode": "deliver", "attempted": 1, "accepted": 0, "retrying": 1,
        }
        assert notify_operations.main(["--deliver"]) == 0
        assert len(received) == 1

        now += timedelta(seconds=6)
        assert notify_operations.main(["--deliver"]) == 0
        assert notify_operations.main(["--deliver"]) == 0
        assert len(received) == 2 and received[0] == received[1]
        path, authorization, event_id, payload = received[0]
        assert (path, authorization) == ("/alerts", "Bearer only-local-receiver")
        assert payload == {"event_id": event_id, "code": "worker_not_online", "severity": "error",
                           "session_id": None, "count": 1, "observed_at": "2026-12-01T09:00:00+00:00"}
        log = capsys.readouterr()
        assert url not in log.out + log.err and "only-local-receiver" not in log.out + log.err


def test_daily_renewal_http_retries_without_comment_source(real_source_client, monkeypatch, capsys):
    client = real_source_client
    actor = admin_token(client)
    now = datetime(2026, 12, 1, 0, 59, tzinfo=UTC)
    merchant = data(send(client, "POST", "/admin/users", actor, {
        "username": "private-renewal-account", "workspace_name": "私有续期工作区", "valid_until": "2099-12-31",
    }), 201)
    state = client.app.state
    with state.session_factory.begin() as db:
        db.get(Entitlement, merchant["workspace_id"]).valid_until = now + timedelta(days=5)
    with state.session_factory.begin() as db:
        scan_alerts(db, now)
    monkeypatch.setenv("ZBZS_DATABASE_URL", state.settings.database_url)
    monkeypatch.setenv("ZBZS_DEV_MODE", "1")
    monkeypatch.setenv("ZBZS_FIXTURE_SOURCE", "0")
    monkeypatch.setenv(RENEWAL_TIME, "09:00")
    for key in ("ZBZS_DOUYINLIVE_HTTP_URL", "ZBZS_DOUYINLIVE_WS_URL", "ZBZS_DOUYINLIVE_API_KEY", TOKEN):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(notify_operations, "utc_now", lambda: now)

    with local_receiver(503, 204, 204) as (url, received):
        monkeypatch.setenv(URL, url)
        assert notify_operations.main([]) == 0
        assert json.loads(capsys.readouterr().out) == {"mode": "preview", "alerts": {}, "renewal_due_soon": 1}
        assert notify_operations.main(["--deliver"]) == 0 and not received
        with state.session_factory() as db:
            assert db.scalar(select(func.count()).select_from(OpsAlertEvent)) == 1

        now += timedelta(minutes=1)
        assert notify_operations.main(["--deliver"]) == 1
        assert notify_operations.main(["--deliver"]) == 0 and len(received) == 1
        now += timedelta(seconds=6)
        assert notify_operations.main(["--deliver"]) == 0
        assert notify_operations.main(["--deliver"]) == 0
        assert len(received) == 2 and received[0] == received[1]
        path, auth, event_id, payload = received[0]
        assert (path, auth) == ("/alerts", None)
        assert payload == {"event_id": event_id, "code": "merchant_renewals_due", "severity": "warning",
                           "session_id": None, "count": 1, "observed_at": "2026-12-01T01:00:00+00:00"}

        now += timedelta(days=1)
        assert notify_operations.main(["--deliver"]) == 0 and len(received) == 3
        assert received[-1][2] != event_id
        assert all(row[3]["code"] == "merchant_renewals_due" for row in received)
        with state.session_factory() as db:
            scene_alert = db.scalar(select(OpsAlertEvent).where(OpsAlertEvent.code == "worker_not_online"))
            assert scene_alert.delivered_at is None and scene_alert.resolved_at is None
        log = capsys.readouterr()
        assert merchant["username"] not in log.out + log.err and "私有续期工作区" not in log.out + log.err


def test_incomplete_receiver_headers_cannot_hold_the_notifier(real_source_client, monkeypatch, capsys):
    client = real_source_client
    now = datetime(2026, 12, 1, 1, tzinfo=UTC)
    merchant = data(send(client, "POST", "/admin/users", admin_token(client), {
        "username": "renewal-for-timeout", "workspace_name": "续期测试", "valid_until": "2099-12-31",
    }), 201)
    state = client.app.state
    with state.session_factory.begin() as db:
        db.get(Entitlement, merchant["workspace_id"]).valid_until = now + timedelta(days=5)
    monkeypatch.setenv("ZBZS_DATABASE_URL", state.settings.database_url)
    monkeypatch.setenv("ZBZS_DEV_MODE", "1")
    monkeypatch.setenv("ZBZS_FIXTURE_SOURCE", "0")
    monkeypatch.setenv(RENEWAL_TIME, "09:00")
    monkeypatch.setattr(notify_operations, "utc_now", lambda: now)
    monkeypatch.setattr(notify_operations, "DELIVERY_TIMEOUT", 0.4, raising=False)

    with local_receiver(slow_first=True) as (url, received):
        monkeypatch.setenv(URL, url)
        assert notify_operations.main(["--deliver"]) == 1
        assert json.loads(capsys.readouterr().out) == {"mode": "deliver", "attempted": 2, "accepted": 1, "retrying": 1}
        assert len(received) == 2 and received[0][2] != received[1][2]
        now += timedelta(seconds=6)
        assert notify_operations.main(["--deliver"]) == 0
        assert json.loads(capsys.readouterr().out) == {"mode": "deliver", "attempted": 1, "accepted": 1, "retrying": 0}
        assert len(received) == 3 and received[2] == received[0]


def test_operations_reports_renewals_without_exposing_settings(real_source_client, monkeypatch):
    from app import operations

    client = real_source_client
    actor = admin_token(client)
    merchant = data(send(client, "POST", "/admin/users", actor, {
        "username": "private-statistics", "workspace_name": "续期诊断工作区", "valid_until": "2099-12-31",
    }), 201)
    now = datetime(2026, 12, 1, 1, tzinfo=UTC)
    with client.app.state.session_factory.begin() as db:
        db.get(Entitlement, merchant["workspace_id"]).valid_until = now + timedelta(days=2)
    monkeypatch.setattr(operations, "utc_now", lambda: now)
    monkeypatch.setattr(client.app.state, "runtime_source", None)
    monkeypatch.setenv(URL, "http://127.0.0.1:9/private-webhook")
    monkeypatch.delenv(TOKEN, raising=False)
    for raw, status, show_time, webhook_status in (
        ("", "disabled", None, "unconfigured"),
        ("invalid-private-value", "invalid", None, "unconfigured"),
        ("09:00", "scheduled", "09:00", "configured"),
    ):
        monkeypatch.setenv(RENEWAL_TIME, raw)
        response = send(client, "GET", "/admin/operations", actor)
        snapshot = data(response)
        assert snapshot["source_mode"] == "disabled"
        assert snapshot["renewal_reminders"] == {"status": status, "time": show_time, "due_soon": 1}
        assert snapshot["notification_delivery"]["status"] == webhook_status
        assert all(secret not in response.text for secret in ("private-", "续期诊断工作区"))
    with client.app.state.session_factory() as db:
        assert db.scalar(select(func.count()).select_from(OpsAlertEvent)) == 0


def test_invalid_reminder_time_keeps_operational_preview_and_partial_source_keeps_renewals(
    real_source_client, monkeypatch, capsys,
):
    monkeypatch.setenv("ZBZS_DATABASE_URL", real_source_client.app.state.settings.database_url)
    monkeypatch.setenv("ZBZS_FIXTURE_SOURCE", "0")
    monkeypatch.setenv(RENEWAL_TIME, "24:00")
    assert notify_operations.main([]) == 0
    operational = capsys.readouterr()
    assert json.loads(operational.out) == {"mode": "preview", "alerts": {"worker_not_online": 1}}
    assert "ZBZS_OPS_RENEWAL_REMINDER_TIME" in operational.err and "24:00" not in operational.err

    monkeypatch.setenv(RENEWAL_TIME, "00:00")
    monkeypatch.delenv("ZBZS_DOUYINLIVE_API_KEY")
    assert notify_operations.main([]) == 0
    renewal_only = capsys.readouterr()
    assert json.loads(renewal_only.out) == {"mode": "preview", "alerts": {}, "renewal_due_soon": 0}
    assert "仅处理续期提醒" in renewal_only.err


def test_transport_connection_failure_and_invalid_receiver():
    assert load_alert_webhook(dev_mode=False, environment={}) is None
    for env in ({URL: "http://127.0.0.1:9/test"}, {URL: "https://private@receiver.example/"},
                {URL: "https://receiver.example/", TOKEN: "sent\r\nextra"}, {TOKEN: "token-without-url"}):
        with pytest.raises(ValueError):
            load_alert_webhook(dev_mode=False, environment=env)

    webhook = load_alert_webhook(dev_mode=False, environment={URL: "https://receiver.example/", TOKEN: "safe-token"})
    assert "receiver.example" not in repr(webhook) and "safe-token" not in repr(webhook)

    def offline(request):
        raise httpx.ConnectError("remote error containing receiver URL", request=request)

    async def deliver():
        async with httpx.AsyncClient(transport=httpx.MockTransport(offline)) as client:
            event = AlertDelivery("event", "claim", {"event_id": "event"})
            assert not await notify_operations.deliver_alert(client, webhook, event)

    asyncio.run(deliver())


def test_fixture_or_unconfigured_source_cannot_start_delivery(real_source_client, monkeypatch, capsys):
    monkeypatch.setenv("ZBZS_DATABASE_URL", real_source_client.app.state.engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("ZBZS_FIXTURE_SOURCE", "1")
    monkeypatch.delenv(RENEWAL_TIME, raising=False)
    monkeypatch.setenv(URL, "https://receiver.example/")
    assert notify_operations.main(["--deliver"]) == 2
    assert "需要配置实际评论来源" in capsys.readouterr().err
    monkeypatch.setenv("ZBZS_FIXTURE_SOURCE", "0")
    for key in ("ZBZS_DOUYINLIVE_HTTP_URL", "ZBZS_DOUYINLIVE_WS_URL", "ZBZS_DOUYINLIVE_API_KEY"):
        monkeypatch.delenv(key)
    assert notify_operations.main(["--deliver"]) == 2


def test_watch_recovers_after_database_connection_failure(real_source_client, monkeypatch, capsys):
    monkeypatch.setenv("ZBZS_DATABASE_URL", real_source_client.app.state.engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("ZBZS_FIXTURE_SOURCE", "0")
    monkeypatch.delenv(RENEWAL_TIME, raising=False)
    observe = notify_operations.observe_alerts
    ticks = []

    def intermittent(engine, **options):
        if not ticks:
            raise OperationalError("operations query", {}, RuntimeError("internal database connection details"))
        return observe(engine, **options)

    async def advance(delay):
        ticks.append(delay)
        if len(ticks) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(notify_operations, "observe_alerts", intermittent)
    monkeypatch.setattr(notify_operations, "sleep", advance)
    assert notify_operations.main(["--watch", "--interval-seconds", "5"]) == 130
    assert ticks == [5, 5]
    log = capsys.readouterr()
    assert json.loads(log.out) == {"mode": "preview", "alerts": {"worker_not_online": 1}}
    assert "无法读取或更新告警状态" in log.err and "internal database connection details" not in log.err
