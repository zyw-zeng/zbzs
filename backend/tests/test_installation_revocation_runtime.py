from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.config import Settings
from app.main import create_app
from app.models import RoomGrant
from app.runtime_models import LiveIncident, LiveSession, PlaybackTask
from test_runtime import PREFIX, data, login, send


def test_revoking_one_installation_fences_audio_and_preserves_another(tmp_path, monkeypatch):
    monkeypatch.setenv("ZBZS_MEDIA_DIR", str(tmp_path / "media"))
    settings = Settings(
        dev_mode=True, demo_grants=True, fixture_source=True,
        database_url="sqlite+pysqlite:///" + (tmp_path / "devices.sqlite3").as_posix(),
        signing_key="local-installation-test-signing-key", bootstrap_admin_username="platform-admin",
        bootstrap_admin_password="local-installation-admin-only",
    )
    with TestClient(create_app(settings)) as client:
        admin = login(client, "platform-admin", "local-installation-admin-only", "web")
        owner = data(send(client, "POST", "/admin/users", admin, {
            "username": "test-owner", "workspace_name": "设备联调", "valid_until": "2099-12-31",
        }), 201)
        web = login(client, owner["username"], owner["initial_password"], "web")
        android = login(client, owner["username"], owner["initial_password"], "android")
        backup_android = login(client, owner["username"], owner["initial_password"], "android")
        with client.app.state.session_factory.begin() as db:
            db.add(RoomGrant(workspace_id=owner["workspace_id"], room_key="backup-room", allow_playback=True))

        def prepare(token, room_key):
            room = data(send(client, "POST", "/rooms", web, {"room_key": room_key, "label": room_key}), 201)
            draft = send(client, "POST", "/faq", web, {"room_id": room["id"], "question": "能折叠吗", "answer": "可以。"})
            faq = data(draft, 201)
            data(send(client, "POST", f"/faq/{faq['id']}/publish", web, etag=draft.headers["ETag"]))
            registration = {"installation_id": str(uuid4()), "label": f"设备 {room_key}"}
            install = data(send(client, "POST", "/app/installations", token, registration), 201)
            device = data(send(client, "POST", f"/app/installations/{install['id']}/token", token))["device_token"]
            scene = data(send(client, "POST", "/app/sessions", token, {
                "room_id": room["id"], "device_id": install["id"], "mode": "attended",
            }), 201)
            return registration, install["id"], device, scene["id"]

        registration, device_id, device, scene = prepare(android, "demo-room")
        _, backup_id, backup_device, backup_scene = prepare(backup_android, "backup-room")
        scene_path = f"/app/sessions/{scene}"
        device_path = f"/app/installations/{device_id}"
        with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
            stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
            assert stream.receive_json()["type"] == "sync"
            data(send(client, "POST", scene_path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
            assert stream.receive_json()["payload"]["status"] == "active"
            queued = data(send(client, "POST", scene_path + "/fixture-comments", android, {"text": "能折叠吗"}))
            task = stream.receive_json()
            assert task["type"] == "play" and task["task_id"] == queued["task_id"]
            old_media = f"/devices/media/{task['task_id']}?task_id={task['task_id']}"
            assert send(client, "GET", old_media, device).status_code == 200
            identity = {key: task[key] for key in ("session_id", "task_id", "generation", "lease_id")}
            for seq, status in enumerate(("accepted", "playing"), 1):
                stream.send_json({"v": 1, "type": "playback_ack", **identity, "event_id": str(uuid4()),
                                  "ack_seq": seq, "payload": {"status": status}})
            stream.send_json({"v": 1, "type": "heartbeat", "payload": {"usb_ready": True, "route": "USB"}})
            assert stream.receive_json()["type"] == "lease"

            revoked = data(send(client, "POST", device_path + "/revoke", web, {"reason": "设备遗失"}, key="revoke-test"))
            assert revoked["status"] == "revoked" and not revoked["usb_ready"]
            with pytest.raises(WebSocketDisconnect) as closed:
                stream.receive_json()
            assert closed.value.code == 4401
            assert send(client, "GET", old_media, device).status_code == 401

        assert send(client, "POST", device_path + "/token", android).status_code == 403
        reused = send(client, "POST", "/app/installations", android, registration)
        assert reused.status_code == 403 and reused.json()["error"]["code"] == "installation_revoked"
        assert send(client, "GET", "/me", web).status_code == 200
        with client.app.state.session_factory() as db:
            affected = db.get(LiveSession, scene)
            assert affected.status in ("stopping", "ended") and affected.generation > task["generation"]
            assert affected.lease_id is None and affected.source_owner is None
            assert db.get(PlaybackTask, task["task_id"]).status == "stopped"
            assert db.get(LiveSession, backup_scene).status == "ready"
            assert db.scalar(select(LiveIncident.id).where(LiveIncident.session_id == scene,
                                                            LiveIncident.code == "installation_revoked"))

        backup_path = f"/app/sessions/{backup_scene}"
        assert send(client, "POST", f"/app/installations/{backup_id}/token", backup_android).status_code == 200
        with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {backup_device}"}) as backup:
            backup.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
            assert backup.receive_json()["type"] == "sync"
            data(send(client, "POST", backup_path + "/controls", backup_android,
                      {"action": "start", "expected_generation": 0}), 202)
            assert backup.receive_json()["payload"]["status"] == "active"
            data(send(client, "POST", backup_path + "/fixture-comments", backup_android, {"text": "能折叠吗"}))
            assert backup.receive_json()["type"] == "play"
