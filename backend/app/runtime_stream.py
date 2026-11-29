import asyncio
import json
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select, update
from starlette.concurrency import run_in_threadpool

from .contracts import ApiError
from .db import reserve_sqlite_writer
from .models import Installation
from .narration_runtime import current_task_content, disable_narration, finish_sentence, prepare_sentence, task_voice_available
from .reply_decisions import protected_comment_reason
from .runtime import (OCCUPIED, controller_valid_until, expire_active, fixture_audio, id_value, incident, invalidate,
                      lease_deadline, room_grant, stamp, transfer_protection_active)
from .runtime_contracts import (AUDIO_FOCUS_INTERRUPTION_CODES, TERMINAL_RECEIPT_STATUSES, VOICE_DISABLED,
                                allows_receipt, playback_dispatch_deadline, safe_receipt_error_code,
                                safe_status_reason_code, utc)
from .runtime_models import CommentEvent, DeviceSignal, LiveSession, PlaybackReceipt, PlaybackTask
from .security import authenticate_token

stream_router = APIRouter()


def acknowledge(db, row, device_id, message, received_at) -> str | None:
    payload = message.get("payload")
    generation = message.get("generation")
    if (not isinstance(payload, dict) or not row or message.get("session_id") != row.id
            or type(generation) is not int or generation != row.generation):
        return
    task_id = message.get("task_id")
    event_id = message.get("event_id")
    ack_seq = message.get("ack_seq")
    if (not isinstance(task_id, str) or not 1 <= len(task_id) <= 36 or "\0" in task_id
            or not isinstance(event_id, str) or not 1 <= len(event_id) <= 64 or "\0" in event_id
            or type(ack_seq) is not int or not 0 <= ack_seq < 2**31):
        return
    if row.status != "active" or row.device_id != device_id or message.get("lease_id") != row.lease_id:
        return
    task = db.get(PlaybackTask, task_id, with_for_update=True)
    status = payload.get("status")
    if not task or task.session_id != row.id or task.generation != row.generation or not isinstance(status, str):
        return
    if task.delivery_device_id is not None and task.delivery_device_id != device_id:
        return
    reason = safe_receipt_error_code(status, payload.get("error_code"))
    focus_stop = status == "stopped" and reason in AUDIO_FOCUS_INTERRUPTION_CODES
    if focus_stop and (row.mode != "attended" or not row.lease_id
                       or task.delivery_device_id != device_id or task.dispatched_at is None):
        return
    can_record = allows_receipt(task.status, status)
    # Expiry can win the race with a local stop, even on a task the device was already playing.
    if not can_record and not (focus_stop and task.status == "expired"):
        return
    highest = db.scalar(select(func.max(PlaybackReceipt.ack_seq)).where(PlaybackReceipt.task_id == task.id, PlaybackReceipt.device_id == device_id))
    if db.get(PlaybackReceipt, event_id) or (highest is not None and ack_seq <= highest):
        return
    now = datetime.now(UTC)
    expire_active(db, row, now)
    if row.status != "active":
        return
    if status == "playing" and utc(task.expires_at) <= now:
        return
    if can_record:
        task.status = status
        db.add(PlaybackReceipt(event_id=event_id, task_id=task.id, device_id=device_id, ack_seq=ack_seq,
                               status=status, received_at=received_at, error_code=reason))
        if status in TERMINAL_RECEIPT_STATUSES:
            finish_sentence(db, row, task, now)
        if status == "failed":
            incident(db, row, "device_playback_failed", now)
            return reason
    if focus_stop:
        invalidate(db, row, "paused", reason=reason)
        incident(db, row, reason, now)


def next_play(db, row, signal, now, media):
    db.execute(update(PlaybackTask).where(
        PlaybackTask.session_id == row.id,
        PlaybackTask.status.in_(("queued", "generating", "ready", "dispatched", "accepted", "playing")),
        PlaybackTask.expires_at <= now,
    ).values(status="expired").execution_options(synchronize_session="fetch"))
    busy_kind = db.scalar(select(PlaybackTask.kind).where(
        PlaybackTask.session_id == row.id, PlaybackTask.status.in_(("dispatched", "accepted", "playing")),
    ).limit(1))
    if busy_kind == "reply":
        return None
    candidates = select(PlaybackTask).where(
        PlaybackTask.session_id == row.id, PlaybackTask.generation == row.generation,
        PlaybackTask.expires_at > now,
    ).order_by(PlaybackTask.created_at, PlaybackTask.id).limit(1).with_for_update(skip_locked=True)
    reply = db.scalar(candidates.where(PlaybackTask.kind == "reply", PlaybackTask.status.in_(("queued", "generating", "ready"))))
    if busy_kind:
        if busy_kind == "narration" and reply is None:
            prepare_sentence(db, row, now, media, fixture_audio, busy=True)
        return None
    if reply:
        task = reply
    elif row.narration_enabled:
        task = db.scalar(candidates.where(PlaybackTask.kind == "narration", PlaybackTask.status == "ready"))
        if task is None:
            task = prepare_sentence(db, row, now, media, fixture_audio, busy=False)
    else:
        return None
    if not task or task.status != "ready":
        return None
    if (not task_voice_available(db, row, task) or not current_task_content(db, row, task, now)
            or task.kind == "narration" and not row.narration_enabled):
        task.status = "stopped"
        return None
    dispatched_at = datetime.now(UTC)
    if dispatched_at >= playback_dispatch_deadline(task.expires_at, task.duration_ms):
        task.status = "expired"
        return None
    expire_active(db, row, dispatched_at)
    if row.status != "active" or utc(row.lease_expires_at) < dispatched_at + timedelta(milliseconds=1):
        return None
    signal.send_sequence += 1
    task.status = "dispatched"
    task.dispatched_at = dispatched_at
    task.delivery_device_id = row.device_id
    if task.kind == "narration":
        row.narration_position += 1
    return {
        "v": 1, "type": "play", "event_id": task.id, "seq": signal.send_sequence,
        "session_id": row.id, "task_id": task.id, "generation": row.generation, "lease_id": row.lease_id,
        "config_revision": task.config_revision, "expires_at": stamp(task.expires_at),
        "payload": {"media_id": task.id, "duration_ms": task.duration_ms, "sha256": task.audio_sha256,
                    "size_bytes": task.audio_size, "content_type": "audio/wav", "kind": task.kind},
    }, dispatched_at


def device_route_label(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    label = value[:100]
    if "\0" in label:
        return None
    try:
        label.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return label


def tick(app, token, connection_id, incoming, marker, previous_auth_until=None):
    received_at = datetime.now(UTC)
    with app.state.session_factory() as db:
        reserve_sqlite_writer(db)
        actor = authenticate_token(db, token, app.state.settings)
        if actor.aud != "live_device" or actor.installation_id is None:
            raise ApiError(401, "device_token_required", "需要设备令牌。")
        device_id = actor.installation_id
        kind = incoming.get("type") if incoming else None
        payload = incoming.get("payload") if incoming else None
        fresh = kind in {"hello", "heartbeat", "route_status"} and isinstance(payload, dict) and type(payload.get("usb_ready")) is bool
        replaced = False
        if kind == "hello" and marker is None:
            if not fresh:
                raise ApiError(400, "device_hello_invalid", "设备未报告 USB 状态。")
            installation = db.get(Installation, device_id, with_for_update=True, populate_existing=True)
            if installation is None or installation.revoked_at is not None:
                raise ApiError(401, "installation_revoked", "此安装实例已停用")
            signal = db.get(DeviceSignal, device_id, with_for_update=True)
            if signal is None:
                signal = DeviceSignal(device_id=device_id, workspace_id=actor.workspace_id,
                                      connection_id=connection_id, seen_at=received_at)
                db.add(signal)
            else:
                replaced = bool(signal.connection_id and signal.connection_id != connection_id)
            signal.connection_id = connection_id
        else:
            signal = db.get(DeviceSignal, device_id, with_for_update=True)
            if signal is None or signal.connection_id != connection_id:
                raise ApiError(409, "device_connection_replaced", "设备连接已更新。")
        if fresh:
            signal.seen_at = received_at
            signal.usb_ready = payload["usb_ready"]
            signal.route = device_route_label(payload.get("route"))
        row = db.scalar(select(LiveSession).where(
            LiveSession.device_id == device_id, LiveSession.workspace_id == actor.workspace_id,
            LiveSession.status.in_(OCCUPIED),
        ).with_for_update())
        # A queued heartbeat keeps its original timestamp and cannot renew a lease that expired while locking.
        now = datetime.now(UTC)
        lease_changed = False
        if row:
            expire_active(db, row, now)
        if (row and row.status == "stopping" and not transfer_protection_active(row, now)
                and kind == "stop_ack" and incoming.get("generation") == row.generation and incoming.get("session_id") == row.id):
            row.status, row.stop_confirmation, row.ended_at, row.lease_expires_at = "ended", "device_ack", now, None
        if row and row.status == "starting" and row.mode == "attended" and replaced:
            # The original connection held the local start approval while the source was being confirmed.
            invalidate(db, row, "paused", reason="device_reconnected")
            incident(db, row, "device_reconnected", now)
        if row and row.status == "active" and row.mode == "attended":
            grant = room_grant(db, row, now)
            control_until = controller_valid_until(db, row, now)
            device_until = actor.authenticated_until
            reason = None
            if not grant or not grant.allow_playback or control_until is None or device_until <= now:
                reason = "authorization_revoked"
            elif replaced:
                reason = "device_reconnected"
            elif not signal.usb_ready:
                reason = "usb_unavailable"
            elif not signal.is_fresh(now):
                reason = "device_heartbeat_timeout"
            else:
                running = db.scalar(select(PlaybackTask).where(
                    PlaybackTask.session_id == row.id, PlaybackTask.generation == row.generation,
                    PlaybackTask.status.in_(("dispatched", "accepted", "playing")), PlaybackTask.expires_at > now,
                ).limit(1))
                if running and not task_voice_available(db, row, running):
                    disable_narration(db, row)
                    reason = VOICE_DISABLED
                elif running and not current_task_content(db, row, running, now):
                    if running.kind == "narration":
                        disable_narration(db, row)
                        reason = "narration_changed"
                    else:
                        event = db.get(CommentEvent, running.comment_id)
                        evidence = (event.evidence if event else None) or {}
                        if event is not None and protected_comment_reason(event.text):
                            reason = "reply_policy_blocked"
                        elif evidence.get("type") == "faq":
                            reason = "faq_withdrawn"
                        elif evidence.get("selector") == "deepseek":
                            reason = "model_reply_invalidated"
                        else:
                            reason = "product_fact_changed"
            if reason:
                invalidate(db, row, "paused", reason=reason)
                incident(db, row, reason, now)
            else:
                before = utc(row.lease_expires_at)
                maximum = lease_deadline(now, actor.valid_until, grant, row.source_expires_at,
                                         auth_expires_at=min(control_until, device_until))
                # A verified rotation may cross the old credential's cutoff without renewing USB freshness.
                timely_rotation = previous_auth_until is not None and before == previous_auth_until < maximum
                after = maximum if fresh or timely_rotation else min(before, maximum)
                lease_changed = after != before
                if lease_changed:
                    row.lease_expires_at = after
        defer_play = False
        if kind == "playback_ack":
            # Android reports a USB failure with a separate route frame immediately after this ACK.
            defer_play = acknowledge(db, row, device_id, incoming, received_at) == "media_or_usb_error"
            now = datetime.now(UTC)
        # Sync announces the device sequence immediately preceding any play frame in this tick.
        last_seq = signal.send_sequence or 0
        delivery = None
        if (not defer_play and row and row.status == "active" and row.lease_id
                and row.lease_expires_at and utc(row.lease_expires_at) > now):
            delivery = next_play(db, row, signal, now, app.state.runtime_media)
        if delivery is None:
            now = datetime.now(UTC)
            if row:
                expire_active(db, row, now)
        else:
            play, now = delivery
        current = (row.id, row.generation, row.status, row.lease_id) if row else (None, None, "idle", None)
        messages = []
        lease_ms = max(0, int((utc(row.lease_expires_at) - now).total_seconds() * 1000)) if row and row.lease_id and row.lease_expires_at else 0
        if current != marker:
            # A replacement lease needs a sync so the device can install it before receiving a play frame.
            frame_type = "cancel" if marker and marker[3] and current[3] is None else "sync"
            messages.append({
                "v": 1, "type": frame_type,
                "session_id": current[0], "generation": current[1], "lease_id": current[3],
                "payload": {
                    "status": current[2], "status_reason_code": safe_status_reason_code(row.status_reason_code) if row else None,
                    "remaining_ms": lease_ms, "server_time": stamp(now), "last_seq": last_seq,
                },
            })
        elif fresh or lease_changed:
            messages.append({"v": 1, "type": "lease" if lease_ms else "heartbeat_ack",
                             "session_id": current[0], "generation": current[1],
                             "lease_id": current[3], "payload": {"remaining_ms": lease_ms, "server_time": stamp(now)}})
        if delivery is not None:
            messages.append(play)
        db.commit()
        return messages, current


def close_connection(app, connection_id):
    if not connection_id:
        return
    with app.state.session_factory() as db:
        reserve_sqlite_writer(db)
        # Serialize close with start and reconnect before deciding which scene this connection owned.
        device_id = db.scalar(select(Installation.id).join(DeviceSignal, DeviceSignal.device_id == Installation.id)
                              .where(DeviceSignal.connection_id == connection_id)
                              .with_for_update(of=Installation, key_share=True))
        if device_id is None:
            return
        signal = db.get(DeviceSignal, device_id, with_for_update=True)
        if not signal or signal.connection_id != connection_id:
            return
        # Keep the last observed heartbeat. Only the connection that still owns this row can close it.
        signal.connection_id = ""
        signal.usb_ready = False
        row = db.scalar(select(LiveSession).where(
            LiveSession.device_id == signal.device_id, LiveSession.workspace_id == signal.workspace_id,
            LiveSession.status.in_(("starting", "active")), LiveSession.mode == "attended",
        ).with_for_update())
        if row:
            now = datetime.now(UTC)
            expire_active(db, row, now)
            if row.status in {"starting", "active"}:
                invalidate(db, row, "paused", reason="device_disconnected")
                incident(db, row, "device_disconnected", now)
        db.commit()


def renew_token(app, previous, replacement):
    with app.state.session_factory() as db:
        old = authenticate_token(db, previous, app.state.settings)
        new = authenticate_token(db, replacement, app.state.settings)
        if old.aud != "live_device" or new.aud != "live_device" or any(
            getattr(old, field) != getattr(new, field)
            for field in ("installation_id", "user_id", "workspace_id", "session_id")
        ):
            raise ApiError(401, "device_renewal_mismatch", "设备令牌与当前连接不匹配。")
        return old.authenticated_until


@stream_router.websocket("/devices/stream")
async def device_stream(socket: WebSocket):
    header = socket.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        await socket.close(4401)
        return
    await socket.accept()
    connected = id_value()
    marker = None
    receiver = asyncio.create_task(socket.receive_text())
    try:
        while True:
            done, _ = await asyncio.wait({receiver}, timeout=5 if marker is None else 0.25)
            incoming = None
            if done:
                raw = receiver.result()
                if len(raw) > 16000:
                    await socket.close(4400)
                    break
                incoming = json.loads(raw)
                if not isinstance(incoming, dict) or incoming.get("v") != 1 or marker is None and incoming.get("type") != "hello":
                    await socket.close(4400)
                    break
                receiver = asyncio.create_task(socket.receive_text())
            elif marker is None:
                await socket.close(4408)
                break
            previous_auth_until = None
            if incoming and incoming.get("type") == "renew":
                payload = incoming.get("payload")
                replacement = payload.get("device_token") if isinstance(payload, dict) else None
                if not isinstance(replacement, str) or len(replacement) > 4096:
                    await socket.close(4400)
                    break
                previous_auth_until = await run_in_threadpool(renew_token, socket.app, token, replacement)
                token = replacement
            messages, marker = await run_in_threadpool(tick, socket.app, token, connected, incoming, marker, previous_auth_until)
            if previous_auth_until is not None:
                await socket.send_json({"v": 1, "type": "renewed", "payload": {"server_time": stamp(datetime.now(UTC))}})
            for message in messages:
                await socket.send_json(message)
    except (WebSocketDisconnect, RuntimeError):
        pass
    except ApiError as error:
        await socket.close({400: 4400, 409: 4409}.get(error.status, 4401))
    except (json.JSONDecodeError, UnicodeError):
        await socket.close(4400)
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        if marker is not None:
            await run_in_threadpool(close_connection, socket.app, connected)
