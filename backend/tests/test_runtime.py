import hashlib
import time
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import jwt.api_jwt
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import accounts, runtime, runtime_stream, security
from app.config import Settings
from app.main import create_app

PREFIX = "/api/v1/live"


def send(client, method, path, token=None, payload=None, *, key=None, etag=None):
    headers = {"Idempotency-Key": key or str(uuid4())}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if etag:
        headers["If-Match"] = etag
    options = {"headers": headers}
    if payload is not None:
        options["json"] = payload
    return client.request(method, PREFIX + path, **options)


def data(response, code=200):
    assert response.status_code == code, response.text
    return response.json()["data"]


def login(client, username, password, entry):
    return data(send(client, "POST", "/auth/login", payload={
        "username": username, "password": password, "client": entry,
    }))["access_token"]


def test_admin_to_android_playback_with_idempotent_reply_report(tmp_path, monkeypatch):
    monkeypatch.setenv("ZBZS_MEDIA_DIR", str(tmp_path / "media"))
    settings = Settings(
        dev_mode=True, database_url="sqlite+pysqlite:///" + (tmp_path / "runtime.sqlite3").as_posix(),
        signing_key="test-signing-key-with-at-least-thirty-two-bytes",
        bootstrap_admin_username="platform-admin", bootstrap_admin_password="test-only-admin-password",
        demo_grants=True, fixture_source=True,
    )
    with TestClient(create_app(settings)) as client:
        admin = login(client, "platform-admin", "test-only-admin-password", "web")
        merchant = data(send(client, "POST", "/admin/users", admin, {
            "username": "trial-merchant", "workspace_name": "直播试点", "valid_until": "2099-12-31",
        }), 201)
        web = login(client, "trial-merchant", merchant["initial_password"], "web")
        android = login(client, "trial-merchant", merchant["initial_password"], "android")
        room = data(send(client, "POST", "/rooms", web, {"room_key": "demo-room", "label": "联调房间"}), 201)
        draft = send(client, "POST", "/faq", web, {"room_id": room["id"], "question": "可以折叠吗", "answer": "可以折叠。"})
        faq = data(draft, 201)
        data(send(client, "POST", f"/faq/{faq['id']}/publish", web, etag=draft.headers["ETag"]))
        other_draft = send(client, "POST", "/faq", web, {"room_id": room["id"], "question": "怎样摆放", "answer": "请平放。"})
        other_faq = data(other_draft, 201)
        data(send(client, "POST", f"/faq/{other_faq['id']}/publish", web, etag=other_draft.headers["ETag"]))
        install = data(send(client, "POST", "/app/installations", android, {
            "installation_id": str(uuid4()), "label": "Android USB 联调",
        }), 201)
        bearer = data(send(client, "POST", f"/app/installations/{install['id']}/token", android))["device_token"]
        payload = {"room_id": room["id"], "device_id": install["id"], "mode": "attended"}
        assert send(client, "POST", "/app/sessions", web, payload).status_code in {401, 403}
        created = data(send(client, "POST", "/app/sessions", android, payload, key="create"), 201)
        assert data(send(client, "POST", "/app/sessions", android, payload, key="create"), 201)["id"] == created["id"]
        path = f"/app/sessions/{created['id']}"
        assert send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}).status_code == 409

        with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {bearer}"}) as stream:
            stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
            assert stream.receive_json()["type"] == "sync"
            running = data(send(client, "POST", path + "/controls", android, {
                "action": "start", "expected_generation": 0,
            }), 202)
            assert running["status"] == "active"
            assert stream.receive_json()["payload"]["status"] == "active"
            refreshed = data(send(client, "POST", f"/app/installations/{install['id']}/token", android))["device_token"]
            stream.send_json({"v": 1, "type": "renew", "payload": {"device_token": refreshed}})
            assert stream.receive_json()["type"] == "renewed"
            event = data(send(client, "POST", path + "/fixture-comments", android, {"text": "可以折叠吗"}))
            assert event["decision"] == "queued"
            task = stream.receive_json()
            assert task["type"] == "play"
            assert task["task_id"] == event["task_id"]
            repeated = data(send(client, "POST", path + "/fixture-comments", android, {"text": "可以折叠吗"}))
            assert repeated["decision"] == "duplicate_question" and repeated["task_id"] is None
            media = send(client, "GET", f"/devices/media/{task['task_id']}?task_id={task['task_id']}", bearer)
            assert media.status_code == 200
            assert hashlib.sha256(media.content).hexdigest() == task["payload"]["sha256"]
            waiting = data(send(client, "POST", path + "/fixture-comments", android, {"text": "怎样摆放"}))
            assert waiting["decision"] == "queued"
            current_path = f"/app/sessions/current?device_id={install['id']}"
            report_path = f"/reports/sessions/{created['id']}"

            def assert_playback(status, receipt_status):
                current_response = send(client, "GET", current_path, android)
                report_response = send(client, "GET", report_path, web)
                assert current_response.headers["Cache-Control"] == report_response.headers["Cache-Control"] == "private, no-store"
                android_snapshot = data(current_response)["playback"]
                web_snapshot = data(report_response)["pipeline"]["playback"]
                for snapshot in (android_snapshot, web_snapshot):
                    assert snapshot["as_of"].endswith("+00:00")
                    assert snapshot["available"] is True
                    assert snapshot["pending_tasks"] == 1
                    assert (snapshot["current_task_kind"], snapshot["current_task_status"]) == ("reply", status)
                    assert snapshot["last_receipt_status"] == receipt_status
                    assert bool(snapshot["last_receipt_at"]) == bool(receipt_status)

            assert_playback("dispatched", None)
            headers = {field: task[field] for field in ("task_id", "session_id", "generation", "lease_id")}
            for number, status in enumerate(("accepted", "playing"), 1):
                stream.send_json({"v": 1, "type": "playback_ack", "event_id": str(uuid4()), "ack_seq": number,
                                  **headers, "payload": {"status": status}})
                stream.send_json({"v": 1, "type": "heartbeat", "payload": {"usb_ready": True, "route": "USB"}})
                assert stream.receive_json()["type"] == "lease"
                assert_playback(status, status)
            measured = data(send(client, "GET", f"/reports/playback-latency?room_id={room['id']}", web))
            actual, fixture = measured["items"]
            assert actual["source"] == "douyinlive" and actual["reply_tasks"] == 0
            assert fixture["source"] == "fixture" and fixture["reply_tasks"] == 2 and fixture["sample_count"] == 1
            assert fixture["expired_without_play_count"] == 0 and fixture["p50_ms"] == fixture["p95_ms"] >= 0
            for number in (3, 4):
                stream.send_json({"v": 1, "type": "playback_ack", "event_id": str(uuid4()), "ack_seq": number,
                                  **headers, "payload": {"status": "completed"}})
            for _ in range(30):
                summary = data(send(client, "GET", "/reports/summary?range_days=7", web))
                if summary["reply_count"] == 1:
                    break
                time.sleep(0.025)
            assert summary["reply_count"] == 1
            assert summary["session_count"] == 1
            assert data(send(client, "GET", "/admin/analytics/summary?range_days=30", admin))["reply_count"] == 1
            data(send(client, "POST", f"/admin/users/{merchant['id']}/disable", admin, {"reason": "测试停用"}))
            assert send(client, "GET", f"/devices/media/{task['task_id']}?task_id={task['task_id']}", bearer).status_code in {401, 403}
            assert send(client, "GET", "/reports/summary", web).status_code in {401, 403}


@pytest.mark.parametrize("timely_renewal", [True, False], ids=["timely-renewal", "missed-renewal"])
def test_android_attended_scene_crosses_former_entitlement_cutoff(tmp_path, monkeypatch, timely_renewal):
    old_day = date(2030, 5, 10)
    cutoff = accounts.expiry_cutoff(old_day)
    clock = cutoff - timedelta(seconds=4)

    class ClockMeta(type):
        def __instancecheck__(cls, value):
            # PyJWT still needs to recognize datetimes read from the database.
            return isinstance(value, datetime)

    class FrozenDateTime(datetime, metaclass=ClockMeta):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.timestamp(), tz)

    for module in (jwt.api_jwt, runtime, runtime_stream):
        monkeypatch.setattr(module, "datetime", FrozenDateTime)
    for module in (accounts, security):
        monkeypatch.setattr(module, "utc_now", lambda: FrozenDateTime.now(UTC))

    monkeypatch.setenv("ZBZS_MEDIA_DIR", str(tmp_path / "media"))
    settings = Settings(
        dev_mode=True, database_url="sqlite+pysqlite:///" + (tmp_path / "runtime.sqlite3").as_posix(),
        signing_key="test-signing-key-with-at-least-thirty-two-bytes",
        bootstrap_admin_username="platform-admin", bootstrap_admin_password="test-only-admin-password",
        demo_grants=True, fixture_source=True,
    )
    with TestClient(create_app(settings)) as client:
        admin = login(client, "platform-admin", "test-only-admin-password", "web")
        merchant = data(send(client, "POST", "/admin/users", admin, {
            "username": "renewal-audit", "workspace_name": "续期测试", "valid_until": old_day.isoformat(),
        }), 201)
        account = data(send(client, "POST", "/auth/login", payload={
            "username": "renewal-audit", "password": merchant["initial_password"], "client": "android",
        }))
        android = account["access_token"]
        room = data(send(client, "POST", "/rooms", android, {"room_key": "demo-room", "label": "联调房间"}), 201)
        install = data(send(client, "POST", "/app/installations", android, {
            "installation_id": str(uuid4()), "label": "Android USB",
        }), 201)
        token_path = f"/app/installations/{install['id']}/token"
        original = data(send(client, "POST", token_path, android))
        assert original["expires_in"] == 4
        scene = data(send(client, "POST", "/app/sessions", android, {
            "room_id": room["id"], "device_id": install["id"], "mode": "attended",
        }), 201)
        scene_path = f"/app/sessions/{scene['id']}"
        heartbeat = {"v": 1, "type": "heartbeat", "payload": {"usb_ready": True, "route": "USB"}}
        headers = {"Authorization": f"Bearer {original['device_token']}"}

        with client.websocket_connect(PREFIX + "/devices/stream", headers=headers) as stream:
            stream.send_json({**heartbeat, "type": "hello"})
            assert stream.receive_json()["type"] == "sync"
            active = data(send(client, "POST", scene_path + "/controls", android, {
                "action": "start", "expected_generation": 0,
            }), 202)
            assert active["status"] == "active"
            message = stream.receive_json()
            assert message["payload"]["status"] == "active"
            identity_keys = ("session_id", "generation", "lease_id")
            original_identity = {key: message[key] for key in identity_keys}
            assert original_identity["session_id"] == scene["id"] and original_identity["lease_id"]

            clock = cutoff - timedelta(seconds=2)
            data(send(client, "PATCH", f"/admin/users/{merchant['id']}", admin, {
                "valid_until": (old_day + timedelta(days=4)).isoformat(),
            }))
            if timely_renewal:
                replacement = data(send(client, "POST", token_path, android))
                assert replacement["expires_in"] > 2
                stream.send_json({"v": 1, "type": "renew", "payload": {"device_token": replacement["device_token"]}})
                assert stream.receive_json()["type"] == "renewed"

            stream.send_json(heartbeat)
            lease = stream.receive_json()
            assert lease["type"] == "lease" and lease["payload"]["remaining_ms"] > 3000
            assert {key: lease[key] for key in identity_keys} == original_identity

            clock = cutoff + timedelta(seconds=1)
            stream.send_json(heartbeat)
            if timely_renewal:
                lease = stream.receive_json()
                assert lease["type"] == "lease" and lease["payload"]["remaining_ms"] > 0
                assert {key: lease[key] for key in identity_keys} == original_identity
                renewed = data(send(client, "POST", "/auth/refresh", payload={"refresh_token": account["refresh_token"]}))
                view = data(send(client, "GET", scene_path, renewed["access_token"]))
                assert (view["status"], view["generation"]) == ("active", original_identity["generation"])
                return

            with pytest.raises(WebSocketDisconnect) as closed:
                stream.receive_json()
            assert closed.value.code == 4401

        renewed = data(send(client, "POST", "/auth/refresh", payload={"refresh_token": account["refresh_token"]}))
        view = data(send(client, "GET", scene_path, renewed["access_token"]))
        assert (view["status"], view["status_reason_code"]) == ("paused", "device_disconnected")
        assert view["generation"] > original_identity["generation"]
