"""Accepted room events and speech generation run outside the HTTP process."""

import asyncio
import hashlib
import os
from collections import OrderedDict
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import sessionmaker

from .adapters.deepseek import DeepSeekSelector, SelectorError
from .adapters.douyinlive import CommentCandidate, DouyinLiveAdapter, RoomStatus, SourceUnavailable
from .adapters.minimax import MiniMaxTTS, TtsError
from .config import Settings
from .db import as_utc, create_engine_for, utc_now
from .models import AuthSession, Entitlement, Installation, VoiceProfile, WorkspaceSettings
from .narration_runtime import MAX_NARRATION_MS, current_task_content, disable_narration
from .reply_decisions import ReplyDecision, current_product_evidence, determine_reply, model_question
from .runtime import SIGNAL_TIMEOUT, expire_active, faq_revision, id_value, incident, invalidate, lease_deadline, media_directory, queue_has_room, reply_deadline, room_grant
from .runtime_models import CommentEvent, DeviceSignal, LiveSession, PlaybackTask
from .runtime_source_config import SourceConfig
from .worker_health import publish_heartbeats


SOURCE_LEASE = timedelta(seconds=5)
COMMENT_MAX_AGE = timedelta(seconds=8)
GENERATION_LEASE = timedelta(seconds=9)
MODEL_BUDGET = timedelta(seconds=2.5)
MODEL_ADMISSION_INTERVAL = timedelta(seconds=5)


@dataclass(frozen=True)
class Subscription:
    session_id: str
    generation: int
    owner: str
    live_id: str


def claim_source(sessions):
    now = utc_now()
    with sessions.begin() as db:
        row = db.scalar(select(LiveSession).where(
            LiveSession.source == "douyinlive", LiveSession.status.in_(("starting", "active")),
            or_(LiveSession.source_expires_at <= now, LiveSession.source_expires_at.is_(None), and_(
                LiveSession.status == "starting", LiveSession.source_owner.is_(None),
            )),
        ).order_by(LiveSession.source_expires_at, LiveSession.id).limit(1).with_for_update(skip_locked=True))
        if not row:
            return None
        expire_active(db, row, now)
        if row.status != "starting":
            return None
        row.source_owner = id_value()
        return Subscription(row.id, row.generation, row.source_owner, row.platform_room_key)


def owned_row(db, subscription, now):
    row = db.get(LiveSession, subscription.session_id, with_for_update=True)
    if not row or row.generation != subscription.generation or row.source_owner != subscription.owner:
        return None
    expire_active(db, row, now)
    return row if row.status in {"starting", "active"} else None


def source_failure(sessions, subscription, code):
    now = utc_now()
    with sessions.begin() as db:
        row = owned_row(db, subscription, now)
        if row:
            invalidate(db, row, "paused")
            incident(db, row, code, now)


def authorization(db, row, now):
    controller = db.get(AuthSession, row.controller_session_id)
    entitlement = db.get(Entitlement, row.workspace_id)
    grant = room_grant(db, row, now)
    device = db.get(Installation, row.device_id)
    if (not controller or controller.revoked_at or as_utc(controller.expires_at) <= now or not device
            or device.revoked_at or not entitlement or entitlement.disabled_at
            or as_utc(entitlement.valid_until) <= now or not grant):
        return None, None, "authorization_revoked"
    if row.mode == "attended":
        if not grant.allow_playback:
            return None, None, "authorization_revoked"
        signal = db.get(DeviceSignal, row.device_id)
        if not signal or not signal.usb_ready or as_utc(signal.seen_at) <= now - SIGNAL_TIMEOUT:
            return None, None, "device_route_unavailable"
    return grant, min(as_utc(controller.expires_at), as_utc(entitlement.valid_until)), None


def maintain_source(sessions, subscription, platform_session_id=None):
    now = utc_now()
    with sessions.begin() as db:
        row = owned_row(db, subscription, now)
        if not row:
            return False
        grant, valid_until, reason = authorization(db, row, now)
        if reason:
            invalidate(db, row, "paused")
            incident(db, row, reason, now)
            return False
        if platform_session_id and row.platform_session_id not in (None, platform_session_id):
            invalidate(db, row, "ended")
            row.ended_at = now
            incident(db, row, "platform_session_changed", now)
            return False
        if platform_session_id and row.status == "starting":
            row.platform_session_id = platform_session_id
            row.status = "active"
            row.started_at = row.started_at or now
            if row.mode == "attended":
                row.lease_id = id_value()
                row.lease_expires_at = lease_deadline(now, valid_until, grant, now + SOURCE_LEASE)
        if row.status == "active":
            row.source_expires_at = now + SOURCE_LEASE
        return True


def record_comment(sessions, subscription, event: CommentCandidate, *, model_available=False):
    now = utc_now()
    with sessions.begin() as db:
        row = owned_row(db, subscription, now)
        if not row or row.status != "active" or event.platform_session_id != row.platform_session_id:
            return
        grant, _, reason = authorization(db, row, now)
        if reason:
            return
        if event.source_message_id and db.scalar(select(CommentEvent.id).where(
            CommentEvent.session_id == row.id, CommentEvent.source == row.source,
            CommentEvent.source_message_id == event.source_message_id,
        )):
            return
        message = event.text.strip()[:400]
        if not message:
            return
        result = CommentEvent(
            id=id_value(), session_id=row.id, text=message, source=row.source, decision="shadow",
            source_message_id=event.source_message_id, source_at=event.source_at, received_at=event.received_at,
        )
        db.add(result)
        if len(event.text.strip()) > 400:
            ReplyDecision("ignore", "comment_too_long").record(result)
            return
        fresh = (event.fresh_for_playback and event.source_message_id and event.source_at
                 and now - COMMENT_MAX_AGE <= as_utc(event.source_at) <= now)
        if row.mode == "attended" and not fresh:
            ReplyDecision("ignore", "source_unverified").record(result)
            return
        reply = determine_reply(db, row, message, now)
        if reply.reason_code == "no_match" and fresh:
            settings = db.get(WorkspaceSettings, row.workspace_id)
            if settings and settings.reply_model_mode != "off":
                stage_model_decision(db, row, result, grant, settings, now, model_available)
                return
        if row.mode == "shadow":
            (ReplyDecision("ignore", "shadow_mode", evidence=reply.evidence) if reply.answer else reply).record(result)
            return
        apply_reply(db, row, result, reply, now)


def apply_reply(db, row, result, reply, now):
    reply.record(result)
    if not reply.answer:
        result.decision = "handoff"
        return
    settings = db.get(WorkspaceSettings, row.workspace_id)
    voice = db.get(VoiceProfile, settings.voice_profile_id) if settings and settings.voice_profile_id else None
    if not voice or not voice.enabled or voice.workspace_id != row.workspace_id:
        result.decision = "voice_unavailable"
        ReplyDecision("ignore", "voice_unavailable", evidence=reply.evidence).record(result)
        return
    if not queue_has_room(db, row, now):
        result.decision = "queue_full"
        ReplyDecision("ignore", "queue_full", evidence=reply.evidence).record(result)
        return
    result.decision = "queued"
    db.add(PlaybackTask(
        id=id_value(), session_id=row.id, comment_id=result.id, generation=row.generation, status="queued",
        answer=reply.answer, faq_revision=faq_revision(reply), config_revision=settings.revision, voice_profile_id=voice.id,
        expires_at=reply_deadline(as_utc(result.source_at), reply), created_at=now, audio_sha256="", audio_size=0, duration_ms=0,
    ))


def finish_model_status(event, code, *, state="handoff", action="handoff", evidence=None):
    event.decision = state
    ReplyDecision(action, code, evidence=evidence).record(event)
    event.reply_policy_version = 2


def stage_model_decision(db, row, event, grant, settings, now, available):
    if not grant.allow_model:
        finish_model_status(event, "model_forbidden")
        return
    if not available:
        finish_model_status(event, "model_unavailable")
        return
    blocked, _, _, _ = model_question(db, row, event.text, now)
    if blocked:
        finish_model_status(event, blocked)
        return
    recent = db.scalar(select(CommentEvent.id).where(
        CommentEvent.session_id == row.id, CommentEvent.model_generation.is_not(None),
        CommentEvent.received_at > now - MODEL_ADMISSION_INTERVAL,
    ).limit(1))
    if recent:
        finish_model_status(event, "model_rate_limited")
        return
    event.model_generation = row.generation
    event.model_epoch = settings.reply_model_epoch
    event.model_deadline = min(now + MODEL_BUDGET, as_utc(event.source_at) + COMMENT_MAX_AGE)
    finish_model_status(event, "model_pending", state="model_pending", action="ignore")


@dataclass(frozen=True)
class ModelJob:
    session_id: str
    comment_id: str
    owner: str
    deadline: datetime
    question: str
    choices: list[dict]
    replies: dict[int, ReplyDecision]


def allowed_model_settings(db, row, event, now):
    grant, _, reason = authorization(db, row, now)
    settings = db.get(WorkspaceSettings, row.workspace_id)
    if (reason or not grant or not grant.allow_model or not settings or settings.reply_model_mode == "off"
            or settings.reply_model_epoch != event.model_epoch):
        return None
    return settings


def claim_model_decision(sessions):
    now = utc_now()
    eligible = (CommentEvent.decision == "model_pending", CommentEvent.model_deadline > now)
    with sessions.begin() as db:
        row = db.scalar(select(LiveSession).join(CommentEvent, CommentEvent.session_id == LiveSession.id).where(
            LiveSession.status == "active", *eligible,
        ).order_by(CommentEvent.model_deadline, CommentEvent.id).limit(1).with_for_update(of=LiveSession, skip_locked=True))
        if not row:
            return None
        expire_active(db, row, now)
        event = db.scalar(select(CommentEvent).where(CommentEvent.session_id == row.id, *eligible)
                          .order_by(CommentEvent.model_deadline, CommentEvent.id).limit(1).with_for_update())
        if not event:
            return None
        if row.status != "active" or row.generation != event.model_generation or not allowed_model_settings(db, row, event, now):
            finish_model_status(event, "model_cancelled")
            return None
        blocked, question, choices, replies = model_question(db, row, event.text, now)
        if blocked:
            finish_model_status(event, blocked)
            return None
        event.model_owner = id_value()
        event.decision = "model_running"
        return ModelJob(row.id, event.id, event.model_owner, as_utc(event.model_deadline), question, choices, replies)


def finish_model_decision(sessions, job, *, candidate_id=None, error=None):
    now = utc_now()
    with sessions.begin() as db:
        row = db.get(LiveSession, job.session_id, with_for_update=True)
        if not row:
            return
        expire_active(db, row, now)
        event = db.get(CommentEvent, job.comment_id, with_for_update=True)
        if not event or event.decision != "model_running" or job.owner != event.model_owner:
            return
        settings = allowed_model_settings(db, row, event, now)
        if row.status != "active" or row.generation != event.model_generation or not settings:
            finish_model_status(event, "model_cancelled")
            return
        if job.deadline <= now or error:
            finish_model_status(event, "model_timeout" if job.deadline <= now else error)
            return
        if candidate_id is None:
            finish_model_status(event, "model_abstained")
            return
        reply = job.replies.get(candidate_id) if type(candidate_id) is int else None
        if not reply:
            finish_model_status(event, "model_invalid_result")
            return
        if not current_product_evidence(db, row, reply.evidence, now):
            finish_model_status(event, "model_evidence_changed")
            return
        evidence = {**reply.evidence, "selector": "deepseek", "selector_epoch": event.model_epoch}
        if row.mode == "shadow" or settings.reply_model_mode == "observe":
            finish_model_status(event, "model_observed", state="shadow", action="ignore", evidence=evidence)
        else:
            apply_reply(db, row, event, replace(reply, evidence=evidence), now)
            event.reply_policy_version = 2


async def classify_comments(sessions, selector):
    next_sweep = 0.0
    loop = asyncio.get_running_loop()
    while True:
        if loop.time() >= next_sweep:
            with sessions.begin() as db:
                db.execute(update(CommentEvent).where(
                    CommentEvent.decision.in_(("model_pending", "model_running")), CommentEvent.model_deadline <= utc_now(),
                ).values(decision="handoff", reply_action="handoff", reason_code="model_timeout"))
            next_sweep = loop.time() + 1
        job = claim_model_decision(sessions) if selector else None
        if job is None:
            await asyncio.sleep(0.2)
            continue
        try:
            async with asyncio.timeout(max(0, (job.deadline - utc_now()).total_seconds())):
                choice = await selector.choose(job.question, job.choices)
        except (SelectorError, TimeoutError) as exc:
            finish_model_decision(sessions, job, error=exc.code if isinstance(exc, SelectorError) else "model_timeout")
        else:
            finish_model_decision(sessions, job, candidate_id=choice)


async def read_source(sessions, adapter, subscription, *, model_available=False):
    if not maintain_source(sessions, subscription):
        return
    try:
        probe = await adapter.probe(subscription.live_id)
        if not probe.online or not probe.platform_session_id:
            source_failure(sessions, subscription, f"source_{probe.status}")
            return
        stream = adapter.events(subscription.live_id, confirmed_platform_session_id=probe.platform_session_id,
                                freshness_since=utc_now())
        loop = asyncio.get_running_loop()
        next_check = loop.time() + 1
        async with aclosing(stream):
            pending = asyncio.create_task(anext(stream))
            try:
                while True:
                    done, _ = await asyncio.wait({pending}, timeout=max(0, next_check - loop.time()))
                    if loop.time() >= next_check:
                        if not maintain_source(sessions, subscription):
                            return
                        next_check = loop.time() + 1
                    if not done:
                        continue
                    item = pending.result()
                    if isinstance(item, RoomStatus):
                        if item.status != "online":
                            source_failure(sessions, subscription, f"source_{item.status}")
                            return
                        if not maintain_source(sessions, subscription, probe.platform_session_id):
                            return
                    else:
                        record_comment(sessions, subscription, item, model_available=model_available)
                    pending = asyncio.create_task(anext(stream))
            finally:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
    except StopAsyncIteration:
        source_failure(sessions, subscription, "source_disconnected")
    except (SourceUnavailable, ValueError):
        source_failure(sessions, subscription, "source_unavailable")


@dataclass(frozen=True)
class Generation:
    task_id: str
    session_id: str
    worker: str
    text: str
    provider_voice_id: str
    expires_at: datetime
    kind: str
    workspace_id: str


def claim_generation(sessions, kind=None):
    now = utc_now()
    with sessions.begin() as db:
        task_ready = and_(PlaybackTask.expires_at > now, or_(PlaybackTask.status == "queued", and_(
            PlaybackTask.status == "generating", PlaybackTask.generation_expires_at <= now,
        )))
        if kind is not None:
            task_ready = and_(task_ready, PlaybackTask.kind == kind)
        priority = (PlaybackTask.kind != "reply", PlaybackTask.created_at, PlaybackTask.id)
        row = db.scalar(select(LiveSession).join(PlaybackTask, PlaybackTask.session_id == LiveSession.id).where(
            LiveSession.source == "douyinlive", LiveSession.status == "active", task_ready,
        ).order_by(*priority).limit(1).with_for_update(of=LiveSession, skip_locked=True))
        if not row:
            return None
        expire_active(db, row, now)
        if row.status != "active" or authorization(db, row, now)[2]:
            return None
        task = db.scalar(select(PlaybackTask).where(
            PlaybackTask.session_id == row.id, PlaybackTask.generation == row.generation, task_ready,
        ).order_by(*priority).limit(1).with_for_update())
        if not task:
            return None
        if not current_task_content(db, row, task, now):
            task.status = "stopped"
            return None
        voice = db.get(VoiceProfile, task.voice_profile_id) if task.voice_profile_id else None
        if not voice or not voice.enabled or voice.workspace_id != row.workspace_id:
            if task.kind == "narration":
                disable_narration(db, row)
            task.status = "failed"
            incident(db, row, "voice_unavailable", now)
            return None
        task.status = "generating"
        task.generation_started_at = task.generation_started_at or utc_now()
        task.generation_worker = id_value()
        task.generation_expires_at = min(as_utc(task.expires_at), now + GENERATION_LEASE)
        return Generation(task.id, row.id, task.generation_worker, task.answer, voice.provider_voice_id,
                          as_utc(task.generation_expires_at), task.kind, row.workspace_id)


def finish_generation(sessions, generation, media, *, audio=None, error=None):
    now = utc_now()
    with sessions.begin() as db:
        row = db.get(LiveSession, generation.session_id, with_for_update=True)
        if not row:
            return
        expire_active(db, row, now)
        task = db.get(PlaybackTask, generation.task_id, with_for_update=True)
        if not task or row.status != "active" or task.generation != row.generation or (
            task.status != "generating" or task.generation_worker != generation.worker
        ):
            return
        if authorization(db, row, now)[2]:
            return
        if as_utc(task.expires_at) <= now:
            task.status = "expired"
            return
        if not current_task_content(db, row, task, now):
            task.status = "stopped"
            return
        if generation.expires_at <= now:
            return
        if audio is not None and task.kind == "narration" and audio.duration_ms > MAX_NARRATION_MS:
            error = "narration_audio_too_long"
        if audio is not None and error is None:
            temporary = media / f"{task.id}.{generation.worker}.tmp"
            try:
                media.mkdir(parents=True, exist_ok=True)
                temporary.write_bytes(audio.wav)
                temporary.replace(media / f"{task.id}.wav")
            except OSError:
                error = "audio_storage_error"
        else:
            error = error or "audio_missing"
        if error:
            if task.kind == "narration":
                disable_narration(db, row)
            task.status = "failed"
            incident(db, row, error, now)
            return
        task.audio_sha256 = hashlib.sha256(audio.wav).hexdigest()
        task.audio_size = len(audio.wav)
        task.duration_ms = audio.duration_ms
        task.audio_ready_at = utc_now()
        task.status = "ready"


async def synthesize(sessions, tts, media: Path, kind: str):
    cache = OrderedDict()
    while True:
        generation = claim_generation(sessions, kind)
        if not generation:
            await asyncio.sleep(0.25)
            continue
        remaining = (generation.expires_at - utc_now()).total_seconds()
        cache_key = (generation.workspace_id, generation.provider_voice_id, generation.text)
        try:
            audio = cache.get(cache_key)
            if audio is None:
                async with asyncio.timeout(max(0, remaining)):
                    audio = await tts.synthesize(generation.text, generation.provider_voice_id)
            if kind == "narration" and audio.duration_ms <= MAX_NARRATION_MS:
                cache[cache_key] = audio
                cache.move_to_end(cache_key)
                if len(cache) > 32:
                    cache.popitem(last=False)
        except (TtsError, TimeoutError) as exc:
            code = exc.code if isinstance(exc, TtsError) else "tts_timeout"
            finish_generation(sessions, generation, media, error=code)
        else:
            finish_generation(sessions, generation, media, audio=audio)


async def run_worker(sessions, adapter, tts, media, selector=None, *, identity=None):
    async with asyncio.TaskGroup() as group:
        group.create_task(publish_heartbeats(sessions, tts_configured=tts.configured,
                                             model_configured=selector is not None, identity=identity))
        group.create_task(synthesize(sessions, tts, media, "reply"))
        group.create_task(synthesize(sessions, tts, media, "narration"))
        group.create_task(classify_comments(sessions, selector))
        readers = set()
        while True:
            readers = {task for task in readers if not task.done()}
            if len(readers) < 32:
                subscription = claim_source(sessions)
                if subscription:
                    readers.add(group.create_task(read_source(sessions, adapter, subscription, model_available=selector is not None)))
                    continue
            await asyncio.sleep(0.25)


def main():
    source = SourceConfig.from_env()
    if not source:
        raise SystemExit("Configure ZBZS_DOUYINLIVE_HTTP_URL, ZBZS_DOUYINLIVE_WS_URL and ZBZS_DOUYINLIVE_API_KEY")
    settings = Settings.from_env()
    settings.validate()
    engine = create_engine_for(settings)
    adapter = DouyinLiveAdapter(source.http_url, source.ws_url, source.api_key, timestamp_unit=source.timestamp_unit,
                                timestamp_field=source.timestamp_field)
    try:
        asyncio.run(run_worker(sessionmaker(engine), adapter, MiniMaxTTS.from_env(), media_directory(), DeepSeekSelector.from_env(),
                               identity=os.getenv("ZBZS_LAUNCH_WORKER_ID")))
    except KeyboardInterrupt:
        pass
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
