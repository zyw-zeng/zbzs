import hashlib
import time
from uuid import uuid4

from fastapi.testclient import TestClient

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
