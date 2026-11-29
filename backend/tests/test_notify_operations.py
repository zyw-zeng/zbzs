import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app import notify_operations
from app.ops_alert_config import load_alert_webhook
from app.ops_alert_state import AlertDelivery, OpsAlertEvent
from test_worker import real_source_client


URL = "ZBZS_OPS_ALERT_WEBHOOK_URL"
TOKEN = "ZBZS_OPS_ALERT_WEBHOOK_TOKEN"


def test_real_http_failure_retries_same_event_without_following_redirect(real_source_client, tmp_path, monkeypatch, capsys):
    received = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, self.headers.get("Authorization"), self.headers.get("Idempotency-Key"), payload))
            self.send_response(307 if len(received) == 1 else 204)
            self.send_header("Location", "/unexpected-forward")
            self.end_headers()

        def log_message(self, *_):
            pass

    database_url = real_source_client.app.state.engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("ZBZS_DATABASE_URL", database_url)
    monkeypatch.setenv("ZBZS_DEV_MODE", "1")
    monkeypatch.setenv("ZBZS_FIXTURE_SOURCE", "0")
    now = datetime(2026, 12, 1, 9, tzinfo=UTC)
    monkeypatch.setattr(notify_operations, "utc_now", lambda: now)

    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as receiver:
        listener = Thread(target=receiver.serve_forever, daemon=True)
        listener.start()
        try:
            url = f"http://127.0.0.1:{receiver.server_port}/alerts"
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
        finally:
            receiver.shutdown()
            listener.join(3)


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

    with httpx.Client(transport=httpx.MockTransport(offline)) as client:
        event = AlertDelivery("event", "claim", {"event_id": "event"})
        assert not notify_operations.deliver_alert(client, webhook, event)


def test_fixture_or_unconfigured_source_cannot_start_delivery(real_source_client, monkeypatch, capsys):
    monkeypatch.setenv("ZBZS_DATABASE_URL", real_source_client.app.state.engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("ZBZS_FIXTURE_SOURCE", "1")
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
    observe = notify_operations.observe_alerts
    ticks = []

    def intermittent(engine):
        if not ticks:
            raise OperationalError("operations query", {}, RuntimeError("internal database connection details"))
        return observe(engine)

    def advance(delay):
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
