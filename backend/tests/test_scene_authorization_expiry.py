import asyncio
from contextlib import ExitStack, suppress
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app import runtime, runtime_stream, security, start_readiness, worker
from app.db import utc_now
from app.models import Entitlement, RoomGrant
from app.runtime_models import LiveIncident, LiveSession
from test_audio_readiness import open_room
from test_runtime import PREFIX, data, login, send
from test_worker import PLATFORM_SESSION_ID, provision, real_source_client


@pytest.mark.parametrize("expires", ["entitlement", "room_grant"])
def test_expired_paused_scene_releases_shared_room_after_stop_protection(real_source_client, monkeypatch, expires):
    client = real_source_client
    sessions = client.app.state.session_factory
    original, original_device, original_id = provision(client)
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    _, _, incoming, room_id = open_room(client, admin, "new-room-operator")
    incoming_device = data(send(client, "POST", "/app/installations", incoming, {
        "installation_id": str(uuid4()), "label": "接档设备",
    }), 201)
    incoming_id = data(send(client, "POST", "/app/sessions", incoming, {
        "room_id": room_id, "device_id": incoming_device["id"], "mode": "shadow",
    }), 201)["id"]
    clock = utc_now()
    cutoff = clock + timedelta(seconds=2)

    class TestClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.timestamp(), tz)

    for module in (runtime, runtime_stream):
        monkeypatch.setattr(module, "datetime", TestClock)
    for module in (worker, security, start_readiness):
        monkeypatch.setattr(module, "utc_now", lambda: clock)

    with sessions.begin() as db:
        original_row = db.get(LiveSession, original_id)
        if expires == "entitlement":
            record = db.get(Entitlement, original_row.workspace_id)
        else:
            record = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == original_row.workspace_id))
        record.valid_until = cutoff

    def control(token, scene_id, action, generation):
        return send(client, "POST", f"/app/sessions/{scene_id}/controls", token, {
            "action": action, "expected_generation": generation,
        })

    def connect(stack, token):
        stream = stack.enter_context(client.websocket_connect(
            PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {token}"},
        ))
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        return stream

    def assert_incoming_blocked():
        readiness = (f"/app/rooms/{room_id}/start-readiness?mode=shadow"
                     f"&device_id={incoming_device['id']}&session_id={incoming_id}")
        assert data(send(client, "GET", readiness, incoming))["checks"]["occupancy"] == "room_busy"
        blocked = control(incoming, incoming_id, "start", 0)
        assert (blocked.status_code, blocked.json()["error"]["code"]) == (409, "live_conflict")

    async def reconcile_on_worker_start():
        loop = asyncio.get_running_loop()
        first_pass = asyncio.Event()
        reconcile = worker.reconcile_expired_stops

        def observe(session_factory):
            reconcile(session_factory)
            loop.call_soon_threadsafe(first_pass.set)

        with monkeypatch.context() as running:
            running.setattr(worker, "reconcile_expired_stops", observe)
            task = asyncio.create_task(worker.run_worker(
                sessions, None, SimpleNamespace(configured=False), client.app.state.runtime_media,
            ))
            try:
                await asyncio.wait_for(first_pass.wait(), timeout=10)
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    with ExitStack() as stack:
        original_stream = connect(stack, original_device)
        data(control(original, original_id, "start", 0), 202)
        assert original_stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        active = original_stream.receive_json()
        paused = data(control(original, original_id, "pause", active["generation"]))
        assert original_stream.receive_json()["payload"]["status"] == "paused"

        # A paused source cannot keep a source lease. This alone must not release the room.
        worker.reconcile_expired_stops(sessions)
        assert_incoming_blocked()
        resumed = data(control(original, original_id, "resume", paused["generation"]))
        assert resumed["status"] == "starting"
        assert original_stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        active = original_stream.receive_json()
        paused = data(control(original, original_id, "pause", active["generation"]))
        assert original_stream.receive_json()["payload"]["status"] == "paused"

        transfer_until = None
        if expires == "room_grant":
            backup = data(send(client, "POST", "/app/installations", original, {
                "installation_id": str(uuid4()), "label": "接管设备",
            }), 201)
            backup_token = data(send(client, "POST", f"/app/installations/{backup['id']}/token", original))["device_token"]
            connect(stack, backup_token)
            transferred = data(send(client, "POST", f"/app/sessions/{original_id}/device-transfer", original, {
                "device_id": backup["id"], "expected_generation": paused["generation"],
            }))
            transfer_until = datetime.fromisoformat(transferred["transfer_ready_at"])
            assert transfer_until > cutoff

        clock = cutoff
        assert_incoming_blocked()
        asyncio.run(reconcile_on_worker_start())
        if transfer_until is not None:
            with sessions() as db:
                protected = db.get(LiveSession, original_id)
                assert protected.status == "stopping" and protected.stop_confirmation is None
            assert_incoming_blocked()
            clock = transfer_until
            worker.reconcile_expired_stops(sessions)
        worker.reconcile_expired_stops(sessions)
        with sessions() as db:
            ended = db.get(LiveSession, original_id)
            assert (ended.status, ended.status_reason_code, ended.stop_confirmation) == (
                "ended", "authorization_revoked", "lease_expired",
            )
            assert db.scalars(select(LiveIncident.code).where(
                LiveIncident.session_id == original_id, LiveIncident.code == "authorization_revoked",
            )).all() == ["authorization_revoked"]
        assert data(control(incoming, incoming_id, "start", 0), 202)["status"] == "starting"
