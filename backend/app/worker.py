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
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased, sessionmaker

from .adapters.deepseek import SelectorError
from .adapters.douyinlive import COMMENT_MAX_AGE, CommentCandidate, DouyinLiveAdapter, RoomStatus, SourceUnavailable
from .adapters.minimax import TtsError
from .config import (
    DEFAULT_REPLY_SYNTHESIS_CONCURRENCY, MAX_REPLY_SYNTHESIS_CONCURRENCY, REPLY_SYNTHESIS_CONCURRENCY_ENV,
    Settings, parse_reply_synthesis_concurrency,
)
from .db import as_utc, create_engine_for, utc_now
from .faq_audio import FaqAudioKey, read_faq_audio
from .models import Entitlement, FallbackReply, Installation, Model, NarrationLine, RoomGrant, WorkspaceModel, WorkspaceSettings
from .model_router import ModelSelectorRouter
from .narration_audio import NarrationAudioKey, read_narration_audio
from .narration_runtime import MAX_NARRATION_MS, NARRATION_ORIGIN, current_task_content, disable_narration, enabled_voice
from .provider_usage import lock_provider_workspace, reserve_provider_call
from .reply_decisions import (ReplyDecision, all_product_evidence_current, current_product_evidence, determine_reply,
                              protected_comment_reason, reply_context)
from .runtime import (controller_valid_until, device_route_ready, expire_active, faq_revision, finish_stop, id_value,
                      incident, invalidate, lease_deadline, media_directory, reply_deadline, reply_queue_blocked,
                      request_scene_stop, room_grant)
from .runtime_contracts import playback_dispatch_deadline
from .runtime_models import CommentEvent, LiveSession, PlaybackTask, occupied
from .runtime_source_config import SourceConfig
from .tts_router import DEFAULT_QWEN_INSTRUCTION, QWEN_TTS, TTSRouter, load_overrides, synthesize_voice
from .worker_db import worker_db, worker_transaction
from .worker_health import finalize_heartbeat, publish_heartbeats


SOURCE_LEASE = timedelta(seconds=5)
SOURCE_MAINTENANCE_INTERVAL = 1.0
SOURCE_REVERIFY_INTERVAL = 30.0
SOURCE_EVIDENCE_MAX_AGE = timedelta(seconds=35)
STOP_RECONCILIATION_BATCH_SIZE = 32
GENERATION_LEASE = timedelta(seconds=9)
MODEL_BUDGET = timedelta(seconds=2.5)
MODEL_ADMISSION_INTERVAL = timedelta(seconds=5)
MODEL_SWEEP_BATCH_SIZE = 64
PROVIDER_BUSY_RETRY_SECONDS = 0.1


@dataclass(frozen=True)
class Subscription:
    session_id: str
    generation: int
    owner: str
    live_id: str


def claim_source(sessions):
    with worker_transaction(sessions) as db:
        now = utc_now()
        row = db.scalar(select(LiveSession).where(
            LiveSession.source == "douyinlive", LiveSession.status.in_(("starting", "active")),
            or_(LiveSession.source_expires_at <= now, LiveSession.source_expires_at.is_(None), and_(
                LiveSession.status == "starting", LiveSession.source_owner.is_(None),
            )),
        ).order_by(LiveSession.source_expires_at, LiveSession.id).limit(1).with_for_update(skip_locked=True))
        if not row:
            return None
        expire_active(db, row, utc_now())
        if row.status != "starting":
            return None
        row.source_owner = id_value()
        return Subscription(row.id, row.generation, row.source_owner, row.platform_room_key)


def expired_scene_authorization(now):
    return or_(
        select(Entitlement.workspace_id).where(
            Entitlement.workspace_id == LiveSession.workspace_id, Entitlement.valid_until <= now,
        ).exists(),
        select(RoomGrant.id).where(
            RoomGrant.workspace_id == LiveSession.workspace_id, RoomGrant.platform == "douyin",
            RoomGrant.room_key == LiveSession.platform_room_key, RoomGrant.valid_until <= now,
        ).exists(),
    )


def reconcile_expired_stops(sessions):
    with worker_transaction(sessions) as db:
        now = utc_now()
        # Keep the existing occupied-scene index eligible as old histories grow.
        rows = db.scalars(select(LiveSession).where(
            occupied, or_(
                and_(LiveSession.status == "stopping",
                     or_(LiveSession.lease_expires_at.is_(None), LiveSession.lease_expires_at <= now),
                     or_(LiveSession.transfer_ready_at.is_(None), LiveSession.transfer_ready_at <= now)),
                and_(LiveSession.status.in_(("starting", "active", "paused")), expired_scene_authorization(now)),
            ),
        ).order_by(LiveSession.lease_expires_at.asc().nulls_first(), LiveSession.id)
            .limit(STOP_RECONCILIATION_BATCH_SIZE).with_for_update(skip_locked=True)).all()
        now = utc_now()
        candidates = [row.id for row in rows if row.status != "stopping"]
        # Recheck after taking scene locks to see any renewal committed during selection.
        expired = set(db.scalars(select(LiveSession.id).where(
            LiveSession.id.in_(candidates), expired_scene_authorization(now),
        ))) if candidates else set()
        for row in rows:
            if row.status == "stopping":
                finish_stop(row, now)
            elif row.id in expired:
                request_scene_stop(db, row, now, reason="authorization_revoked")
                incident(db, row, "authorization_revoked", now)


def owned_row(db, subscription):
    row = db.get(LiveSession, subscription.session_id, with_for_update=True)
    now = utc_now()
    if not row or row.generation != subscription.generation or row.source_owner != subscription.owner:
        return None, now
    expire_active(db, row, now)
    return (row if row.status in {"starting", "active"} else None), now


def source_failure(sessions, subscription, code):
    with worker_transaction(sessions) as db:
        row, now = owned_row(db, subscription)
        if row:
            invalidate(db, row, "paused", reason=code)
            incident(db, row, code, now)


def authorization(db, row, now):
    controller_deadline = controller_valid_until(db, row, now)
    entitlement = db.get(Entitlement, row.workspace_id)
    grant = room_grant(db, row, now)
    device = db.get(Installation, row.device_id)
    if (controller_deadline is None or not device
            or device.revoked_at or not entitlement or entitlement.disabled_at
            or as_utc(entitlement.valid_until) <= now or not grant):
        return None, None, "authorization_revoked"
    if row.mode == "attended":
        if not grant.allow_playback:
            return None, None, "authorization_revoked"
        if not device_route_ready(db, row.workspace_id, row.device_id, now):
            return None, None, "device_route_unavailable"
    return grant, min(controller_deadline, as_utc(entitlement.valid_until)), None


def maintain_source(sessions, subscription, platform_session_id=None, *, evidence_expires_at=None):
    with worker_transaction(sessions) as db:
        row, now = owned_row(db, subscription)
        if not row:
            return False
        grant, valid_until, reason = authorization(db, row, now)
        if reason:
            invalidate(db, row, "paused", reason=reason)
            incident(db, row, reason, now)
            return False
        source_deadline = now + SOURCE_LEASE
        if evidence_expires_at is not None:
            source_deadline = min(source_deadline, evidence_expires_at)
            if source_deadline <= now:
                invalidate(db, row, "paused", reason="source_lease_expired")
                incident(db, row, "source_lease_expired", now)
                return False
        if platform_session_id and row.platform_session_id not in (None, platform_session_id):
            request_scene_stop(db, row, now, reason="platform_session_changed")
            incident(db, row, "platform_session_changed", now)
            return False
        if platform_session_id and row.status == "starting":
            row.platform_session_id = platform_session_id
            row.status = "active"
            row.started_at = row.started_at or now
            if row.mode == "attended":
                row.lease_id = id_value()
                row.lease_expires_at = lease_deadline(now, valid_until, grant, source_deadline)
        if row.status == "active":
            row.source_expires_at = source_deadline
        return True


def record_comment(sessions, subscription, event: CommentCandidate, *, model_available=False):
    with worker_transaction(sessions) as db:
        row, now = owned_row(db, subscription)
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
        fresh = event.is_fresh_at(now)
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
        result.decision = "fallback"
        return
    settings = db.get(WorkspaceSettings, row.workspace_id)
    voice = enabled_voice(db, row.workspace_id, settings.voice_profile_id) if settings else None
    if voice is None:
        result.decision = "voice_unavailable"
        ReplyDecision("ignore", "voice_unavailable", evidence=reply.evidence).record(result)
        return
    if reply_queue_blocked(db, row, result, reply, voice.id, now):
        return
    result.decision = "queued"
    db.add(PlaybackTask(
        id=id_value(), session_id=row.id, comment_id=result.id, generation=row.generation, status="queued",
        delivery_device_id=row.device_id,
        answer=reply.answer, faq_revision=faq_revision(reply), config_revision=settings.revision, voice_profile_id=voice.id,
        expires_at=reply_deadline(as_utc(result.received_at), reply),
        created_at=now, audio_sha256="", audio_size=0, duration_ms=0,
    ))
    if reply.evidence and reply.evidence.get("type") == "fallback":
        fallback = db.get(FallbackReply, row.workspace_id)
        if fallback is not None:
            fallback.fallback_used_at = now


def finish_model_status(event, code, *, state="fallback", action="fallback", evidence=None):
    event.decision = state
    ReplyDecision(action, code, evidence=evidence).record(event)


def stage_model_decision(db, row, event, grant, settings, now, available):
    if not grant.allow_model:
        finish_model_status(event, "model_forbidden")
        return
    if not available:
        finish_model_status(event, "model_unavailable")
        return
    blocked, _, _, _ = reply_context(db, row, event.text, now)
    if blocked:
        finish_model_status(event, blocked, action="ignore")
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
    knowledge: str
    recent: list[str]
    workspace_id: str
    provider: str = "deepseek"
    model_id: str | None = None


def allowed_model_settings(db, row, event, now):
    grant, _, reason = authorization(db, row, now)
    settings = db.get(WorkspaceSettings, row.workspace_id)
    if (reason or not grant or not grant.allow_model or not settings or settings.reply_model_mode == "off"
            or settings.reply_model_epoch != event.model_epoch):
        return None
    return settings


def claim_model_decision(sessions):
    with worker_transaction(sessions) as db:
        now = utc_now()
        eligible = (CommentEvent.decision == "model_pending", CommentEvent.model_deadline > now)
        row = db.scalar(select(LiveSession).join(CommentEvent, CommentEvent.session_id == LiveSession.id).where(
            LiveSession.status == "active", *eligible,
        ).order_by(CommentEvent.model_deadline, CommentEvent.id).limit(1).with_for_update(of=LiveSession, skip_locked=True))
        if not row:
            return None
        event = db.scalar(select(CommentEvent).where(CommentEvent.session_id == row.id, *eligible)
                          .order_by(CommentEvent.model_deadline, CommentEvent.id).limit(1).with_for_update())
        now = utc_now()
        expire_active(db, row, now)
        if not event or event.decision != "model_pending":
            return None
        if row.status != "active" or row.generation != event.model_generation or not allowed_model_settings(db, row, event, now):
            finish_model_status(event, "model_cancelled")
            return None
        if as_utc(event.model_deadline) <= now:
            finish_model_status(event, "model_timeout")
            return None
        settings = allowed_model_settings(db, row, event, now)
        blocked, question, knowledge, recent = reply_context(db, row, event.text, now)
        if blocked:
            finish_model_status(event, blocked, action="ignore")
            return None
        event.model_owner = id_value()
        event.decision = "model_running"
        provider = "deepseek"
        model_id = None
        binding = db.get(WorkspaceModel, row.workspace_id)
        if binding is not None:
            model = db.get(Model, binding.model_id)
            if model is not None and model.enabled:
                provider = model.provider
                model_id = model.model
        return ModelJob(row.id, event.id, event.model_owner, as_utc(event.model_deadline), question, knowledge, recent,
                        row.workspace_id, provider, model_id)


def lock_provider_record(db, model, record_id):
    # Do not wait on a scene or its job while holding the shared workspace quota lock.
    record = db.get(model, record_id, with_for_update={"skip_locked": True})
    if record is not None:
        return record, None
    return None, "busy" if db.get(model, record_id) is not None else "cancelled"


def reserve_model_attempt(sessions, job):
    with worker_transaction(sessions) as db:
        if not lock_provider_workspace(db, job.workspace_id):
            return "cancelled"
        row, blocked = lock_provider_record(db, LiveSession, job.session_id)
        if blocked:
            return blocked
        event, blocked = lock_provider_record(db, CommentEvent, job.comment_id)
        if blocked:
            return blocked
        now = utc_now()
        if job.deadline <= now:
            return "expired"
        if (row.workspace_id != job.workspace_id or event.session_id != row.id
                or event.decision != "model_running" or event.model_owner != job.owner):
            return "cancelled"
        if event.model_deadline is None or as_utc(event.model_deadline) <= now:
            return "expired"
        expire_active(db, row, now)
        if row.status != "active" or row.generation != event.model_generation or not allowed_model_settings(db, row, event, now):
            return "cancelled"
        blocked = protected_comment_reason(event.text)
        if blocked:
            finish_model_status(event, blocked, action="ignore")
            return "cancelled"
        return reserve_provider_call(db, row.workspace_id, "deepseek", deadline=job.deadline)


def finish_model_decision(sessions, job, *, generated=None, error=None):
    with worker_transaction(sessions) as db:
        row = db.get(LiveSession, job.session_id, with_for_update=True)
        if not row:
            return
        event = db.get(CommentEvent, job.comment_id, with_for_update=True)
        now = utc_now()
        expire_active(db, row, now)
        if not event or event.decision != "model_running" or job.owner != event.model_owner:
            return
        settings = allowed_model_settings(db, row, event, now)
        if row.status != "active" or row.generation != event.model_generation or not settings:
            finish_model_status(event, "model_cancelled")
            return
        blocked = protected_comment_reason(event.text)
        if blocked:
            finish_model_status(event, blocked, action="ignore")
            return
        if job.deadline <= now or error:
            finish_model_status(event, "model_timeout" if job.deadline <= now else error)
            return
        if generated is None:
            finish_model_status(event, "model_abstained")
            return
        text, kind = generated
        if not text:
            finish_model_status(event, "model_invalid_result")
            return
        reply = ReplyDecision("speak", "model_reply", text,
                              {"type": "generated", "kind": kind, "selector": job.provider,
                               "selector_epoch": event.model_epoch})
        if row.mode == "shadow" or settings.reply_model_mode == "observe":
            finish_model_status(event, "model_observed", state="shadow", action="ignore", evidence=reply.evidence)
        else:
            apply_reply(db, row, event, reply, now)


def expire_model_decisions(sessions):
    with worker_transaction(sessions) as db:
        # One locked historical comment must not stall current decisions in other rooms.
        expired = select(CommentEvent.id).where(
            CommentEvent.decision.in_(("model_pending", "model_running")), CommentEvent.model_deadline <= utc_now(),
        ).order_by(CommentEvent.model_deadline, CommentEvent.id).limit(MODEL_SWEEP_BATCH_SIZE).with_for_update(skip_locked=True)
        db.execute(update(CommentEvent).where(CommentEvent.id.in_(expired))
                   .values(decision="fallback", reply_action="fallback", reason_code="model_timeout"))


async def reserve_worker_attempt(sessions, reserve, job, *, deadline):
    try:
        while utc_now() < deadline:
            outcome = await worker_db(sessions, reserve, job)
            if outcome != "busy":
                return outcome or "unavailable"
            remaining = (deadline - utc_now()).total_seconds()
            if remaining > 0:
                await asyncio.sleep(min(PROVIDER_BUSY_RETRY_SECONDS, remaining))
        return "expired"
    except SQLAlchemyError:
        return "unavailable"


async def classify_comments(sessions, selector):
    next_sweep = 0.0
    loop = asyncio.get_running_loop()
    while True:
        if loop.time() >= next_sweep:
            await worker_db(sessions, expire_model_decisions)
            next_sweep = loop.time() + 1
        job = await worker_db(sessions, claim_model_decision) if selector else None
        if job is None:
            await asyncio.sleep(0.2)
            continue
        try:
            reservation = await reserve_worker_attempt(sessions, reserve_model_attempt, job, deadline=job.deadline)
            if reservation != "accepted":
                code = {"cancelled": "model_cancelled", "expired": "model_timeout", "exhausted": "model_quota_exhausted",
                        "unavailable": "model_quota_unavailable"}[reservation]
                raise SelectorError(code)
            remaining = (job.deadline - utc_now()).total_seconds()
            if remaining <= 0:
                raise TimeoutError
            async with asyncio.timeout(remaining):
                generated = await selector.generate_reply(job.question, job.knowledge, job.recent)
        except (SelectorError, TimeoutError) as exc:
            await worker_db(sessions, finish_model_decision, job,
                            error=exc.code if isinstance(exc, SelectorError) else "model_timeout")
        else:
            await worker_db(sessions, finish_model_decision, job, generated=generated)


async def probe_source(adapter, live_id):
    checked = await adapter.probe(live_id)
    return (checked, utc_now() + SOURCE_EVIDENCE_MAX_AGE,
            asyncio.get_running_loop().time() + SOURCE_REVERIFY_INTERVAL)


async def read_source(sessions, adapter, subscription, *, model_available=False):
    if not await worker_db(sessions, maintain_source, subscription):
        return
    try:
        probe, evidence_expires_at, next_probe_at = await probe_source(adapter, subscription.live_id)
        if not probe.online or not probe.platform_session_id:
            await worker_db(sessions, source_failure, subscription, f"source_{probe.status}")
            return
        stream = adapter.events(subscription.live_id, confirmed_platform_session_id=probe.platform_session_id,
                                freshness_since=utc_now())
        loop = asyncio.get_running_loop()
        next_check = loop.time() + SOURCE_MAINTENANCE_INTERVAL
        source_online = False
        async with aclosing(stream):
            pending_frame = asyncio.create_task(anext(stream))
            pending_probe = None
            try:
                while True:
                    if source_online and pending_probe is None and loop.time() >= next_probe_at:
                        pending_probe = asyncio.create_task(probe_source(adapter, subscription.live_id))
                    tasks = {pending_frame}
                    wake_at = next_check
                    if pending_probe is not None:
                        tasks.add(pending_probe)
                    elif source_online:
                        wake_at = min(wake_at, next_probe_at)
                    done, _ = await asyncio.wait(tasks, timeout=max(0, wake_at - loop.time()))

                    # A completed HTTP check can prove a new session even when the old socket closes.
                    if pending_probe in done and not pending_probe.cancelled() and pending_probe.exception() is None:
                        confirmed, confirmed_until, _ = pending_probe.result()
                        if (confirmed.online and confirmed.platform_session_id
                                and confirmed.platform_session_id != probe.platform_session_id):
                            await worker_db(sessions, maintain_source, subscription, confirmed.platform_session_id,
                                            evidence_expires_at=confirmed_until)
                            return

                    item = pending_frame.result() if pending_frame in done else None
                    if isinstance(item, RoomStatus) and item.status != "online":
                        await worker_db(sessions, source_failure, subscription, f"source_{item.status}")
                        return

                    if pending_probe in done:
                        try:
                            checked, evidence_expires_at, next_probe_at = pending_probe.result()
                        except (SourceUnavailable, ValueError):
                            await worker_db(sessions, source_failure, subscription, "source_unavailable")
                            return
                        pending_probe = None
                        if not checked.online or not checked.platform_session_id:
                            await worker_db(sessions, source_failure, subscription, f"source_{checked.status}")
                            return
                        if not await worker_db(sessions, maintain_source, subscription, checked.platform_session_id,
                                               evidence_expires_at=evidence_expires_at):
                            return

                    if loop.time() >= next_check:
                        if not await worker_db(sessions, maintain_source, subscription, evidence_expires_at=evidence_expires_at):
                            return
                        next_check = loop.time() + SOURCE_MAINTENANCE_INTERVAL
                    if item is None:
                        continue
                    if isinstance(item, RoomStatus):
                        if not source_online:
                            if not await worker_db(sessions, maintain_source, subscription, probe.platform_session_id,
                                                   evidence_expires_at=evidence_expires_at):
                                return
                            source_online = True
                    else:
                        await worker_db(sessions, record_comment, subscription, item, model_available=model_available)
                    pending_frame = asyncio.create_task(anext(stream))
            finally:
                remaining = (pending_frame,) if pending_probe is None else (pending_frame, pending_probe)
                for pending in remaining:
                    pending.cancel()
                await asyncio.gather(*remaining, return_exceptions=True)
    except StopAsyncIteration:
        await worker_db(sessions, source_failure, subscription, "source_disconnected")
    except (SourceUnavailable, ValueError):
        await worker_db(sessions, source_failure, subscription, "source_unavailable")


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
    voice_revision: int = 1
    faq_audio_key: FaqAudioKey | None = None
    narration_audio_key: NarrationAudioKey | None = None
    provider: str = "minimax"
    model: str | None = None
    emotion: str | None = None
    tts_instruction: str | None = None


def _faq_audio_key(db, row, task, voice) -> FaqAudioKey | None:
    if task.kind != "reply" or task.faq_revision <= 0:
        return None
    evidence = db.scalar(select(CommentEvent.evidence).where(
        CommentEvent.id == task.comment_id, CommentEvent.session_id == row.id,
        CommentEvent.source == row.source, CommentEvent.reply_action == "speak",
    ))
    if not isinstance(evidence, dict) or evidence.get("type") != "faq":
        return None
    revision = evidence.get("revision")
    epoch = evidence.get("publication_epoch", 0)
    faq_id = evidence.get("id")
    if (type(revision) is not int or revision != task.faq_revision
            or type(epoch) is not int or epoch < 0 or not isinstance(faq_id, str) or not faq_id):
        return None
    return FaqAudioKey(faq_id=faq_id, workspace_id=row.workspace_id, revision=revision, publication_epoch=epoch,
                       voice_profile_id=voice.id, provider_voice_id=voice.provider_voice_id, text=task.answer,
                       voice_revision=voice.availability_revision, provider=voice.provider, model=voice.model)


def _narration_audio_key(db, row, task, voice) -> NarrationAudioKey | None:
    if task.kind != "narration":
        return None
    evidence = db.scalar(select(CommentEvent.evidence).where(
        CommentEvent.id == task.comment_id, CommentEvent.session_id == row.id,
        CommentEvent.source == NARRATION_ORIGIN, CommentEvent.decision == "internal",
    ))
    if not isinstance(evidence, dict):
        return None
    script_id = evidence.get("script_id")
    publication = evidence.get("publication")
    position = evidence.get("position")
    if (not isinstance(script_id, str) or not script_id or not publication or publication != row.narration_publication
            or type(position) is not int or position < 0):
        return None
    return NarrationAudioKey(script_id=script_id, workspace_id=row.workspace_id, publication=publication,
                             position=position, voice_profile_id=voice.id, provider_voice_id=voice.provider_voice_id,
                             text=task.answer, voice_revision=voice.availability_revision,
                             provider=voice.provider, model=voice.model,
                             emotion=_narration_emotion(db, task),
                             tts_instruction=DEFAULT_QWEN_INSTRUCTION if voice.provider == QWEN_TTS else None)


def _narration_emotion(db, task) -> str | None:
    if task.kind != "narration":
        return None
    evidence = db.scalar(select(CommentEvent.evidence).where(CommentEvent.id == task.comment_id))
    line_id = evidence.get("line_id") if isinstance(evidence, dict) else None
    line = db.get(NarrationLine, line_id) if isinstance(line_id, str) else None
    if line is None:
        return None
    segment_index = evidence.get("segment") if isinstance(evidence, dict) else None
    if isinstance(segment_index, int) and isinstance(line.emotion_segments, list) and segment_index < len(line.emotion_segments):
        item = line.emotion_segments[segment_index]
        if isinstance(item, dict):
            return item.get("emotion")
    return line.emotion


def _generation_ready(now: datetime, kind: str | None):
    running = aliased(PlaybackTask)
    live_lease = select(running.id).where(
        running.session_id == PlaybackTask.session_id, running.generation == PlaybackTask.generation,
        running.kind == PlaybackTask.kind, running.status == "generating", running.generation_expires_at > now,
        running.expires_at > now,
    ).correlate(PlaybackTask).exists()
    ready = and_(
        PlaybackTask.expires_at > now,
        or_(PlaybackTask.status == "queued", and_(
            PlaybackTask.status == "generating", PlaybackTask.generation_expires_at <= now,
        )),
        ~live_lease,
    )
    return and_(ready, PlaybackTask.kind == kind) if kind is not None else ready


def claim_generation(sessions, kind=None):
    with worker_transaction(sessions) as db:
        now = utc_now()
        priority = (PlaybackTask.kind != "reply", PlaybackTask.created_at, PlaybackTask.id)
        row = db.scalar(select(LiveSession).join(PlaybackTask, PlaybackTask.session_id == LiveSession.id).where(
            LiveSession.source == "douyinlive", LiveSession.status == "active",
            PlaybackTask.generation == LiveSession.generation, _generation_ready(now, kind),
        ).order_by(*priority).limit(1).with_for_update(of=LiveSession, skip_locked=True))
        if not row:
            return None
        now = utc_now()
        expire_active(db, row, now)
        if row.status != "active":
            return None
        # The candidate query may predate another worker's commit. Check for its lease under the scene lock.
        task = db.scalar(select(PlaybackTask).where(
            PlaybackTask.session_id == row.id, PlaybackTask.generation == row.generation, _generation_ready(now, kind),
        ).order_by(*priority).limit(1).with_for_update())
        if not task:
            return None
        now = utc_now()
        expire_active(db, row, now)
        if row.status != "active" or as_utc(task.expires_at) <= now:
            return None
        _, _, reason = authorization(db, row, now)
        if reason:
            invalidate(db, row, "paused", reason=reason)
            incident(db, row, reason, now)
            return None
        if not current_task_content(db, row, task, now):
            task.status = "stopped"
            return None
        voice = enabled_voice(db, row.workspace_id, task.voice_profile_id)
        if voice is None:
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
                          as_utc(task.generation_expires_at), task.kind, row.workspace_id,
                          voice_revision=voice.availability_revision,
                          faq_audio_key=_faq_audio_key(db, row, task, voice),
                          narration_audio_key=_narration_audio_key(db, row, task, voice),
                           provider=voice.provider, model=voice.model,
                           emotion=_narration_emotion(db, task),
                           tts_instruction=DEFAULT_QWEN_INSTRUCTION if voice.provider == QWEN_TTS else None)


def reserve_generation_attempt(sessions, generation):
    with worker_transaction(sessions) as db:
        if not lock_provider_workspace(db, generation.workspace_id):
            return "cancelled"
        row, blocked = lock_provider_record(db, LiveSession, generation.session_id)
        if blocked:
            return blocked
        task, blocked = lock_provider_record(db, PlaybackTask, generation.task_id)
        if blocked:
            return blocked
        now = utc_now()
        if generation.expires_at <= now:
            return "expired"
        if (row.workspace_id != generation.workspace_id or task.session_id != row.id
                or task.generation != row.generation or task.status != "generating"
                or task.generation_worker != generation.worker):
            return "cancelled"
        if task.generation_expires_at is None or min(as_utc(task.generation_expires_at), as_utc(task.expires_at)) <= now:
            return "expired"
        expire_active(db, row, now)
        if (row.status != "active" or authorization(db, row, now)[2]
                or not current_task_content(db, row, task, now)):
            return "cancelled"
        voice = enabled_voice(db, row.workspace_id, task.voice_profile_id)
        if voice is None or voice.availability_revision != generation.voice_revision:
            return "cancelled"
        # Even the shortest nonempty WAV needs time to reach and play on the device.
        playback_cutoff = playback_dispatch_deadline(task.expires_at, 1)
        reservation = reserve_provider_call(db, row.workspace_id, "minimax",
                                            deadline=min(generation.expires_at, playback_cutoff))
        if reservation == "expired" and playback_cutoff <= utc_now():
            task.status = "expired"
        return reservation


def finish_generation(sessions, generation, media, *, audio=None, error=None, cancelled=False):
    with worker_transaction(sessions) as db:
        row = db.get(LiveSession, generation.session_id, with_for_update=True)
        if not row:
            return
        task = db.get(PlaybackTask, generation.task_id, with_for_update=True)
        now = utc_now()
        expire_active(db, row, now)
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
        voice = enabled_voice(db, row.workspace_id, task.voice_profile_id)
        if voice is None or voice.availability_revision != generation.voice_revision:
            task.status = "stopped"
            return
        if generation.expires_at <= now or task.generation_expires_at is None or as_utc(task.generation_expires_at) <= now:
            return
        if cancelled:
            task.status = "stopped"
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
            elif error in {"tts_quota_exhausted", "tts_quota_unavailable"}:
                event = db.get(CommentEvent, task.comment_id)
                if event and event.session_id == row.id:
                    event.decision = event.reply_action = "fallback"
                    event.reason_code = error
            task.status = "failed"
            incident(db, row, error, now)
            return
        task.audio_sha256 = hashlib.sha256(audio.wav).hexdigest()
        task.audio_size = len(audio.wav)
        task.duration_ms = audio.duration_ms
        task.audio_ready_at = utc_now()
        task.status = "ready"


def read_generation_audio(sessions, reader, key, cache_profile):
    with worker_transaction(sessions, write=False) as db:
        return reader(db, key, cache_profile)


async def synthesize(sessions, tts, media: Path, kind: str):
    cache = OrderedDict()
    cache_profile = getattr(tts, "cache_profile", None)
    read_cache = read_faq_audio if kind == "reply" else read_narration_audio
    while True:
        generation = await worker_db(sessions, claim_generation, kind)
        if not generation:
            await asyncio.sleep(0.25)
            continue
        narration_key = generation.narration_audio_key
        persistent_key = generation.faq_audio_key if kind == "reply" else narration_key
        cache_key = (generation.workspace_id, generation.provider, generation.model,
                     generation.provider_voice_id, generation.voice_revision, generation.text,
                     generation.emotion, generation.tts_instruction, narration_key)
        try:
            audio = cache.get(cache_key)
            if audio is None and cache_profile and persistent_key and generation.expires_at > utc_now():
                try:
                    audio = await worker_db(sessions, read_generation_audio, read_cache, persistent_key, cache_profile)
                except SQLAlchemyError:
                    audio = None
            if audio is None:
                if not tts.configured:
                    raise TtsError("tts_unconfigured")
                reservation = await reserve_worker_attempt(sessions, reserve_generation_attempt, generation,
                                                           deadline=generation.expires_at)
                if reservation == "cancelled":
                    await worker_db(sessions, finish_generation, generation, media, cancelled=True)
                    continue
                if reservation != "accepted":
                    code = {"expired": "tts_timeout", "exhausted": "tts_quota_exhausted",
                            "unavailable": "tts_quota_unavailable"}[reservation]
                    raise TtsError(code)
                remaining = (generation.expires_at - utc_now()).total_seconds()
                if remaining <= 0:
                    raise TimeoutError
                async with asyncio.timeout(remaining):
                    audio = await synthesize_voice(tts, generation.text, generation.provider,
                                                   generation.provider_voice_id, generation.model,
                                                   generation.emotion, generation.tts_instruction)
            if kind == "narration" and audio.duration_ms <= MAX_NARRATION_MS:
                cache[cache_key] = audio
                cache.move_to_end(cache_key)
                if len(cache) > 32:
                    cache.popitem(last=False)
        except (TtsError, TimeoutError) as exc:
            code = exc.code if isinstance(exc, TtsError) else "tts_timeout"
            await worker_db(sessions, finish_generation, generation, media, error=code)
        else:
            await worker_db(sessions, finish_generation, generation, media, audio=audio)


async def run_worker(sessions, adapter, tts, media, selector=None, *, identity=None,
                     reply_concurrency: int = DEFAULT_REPLY_SYNTHESIS_CONCURRENCY):
    if type(reply_concurrency) is not int or not 1 <= reply_concurrency <= MAX_REPLY_SYNTHESIS_CONCURRENCY:
        raise ValueError(f"reply_concurrency must be an integer from 1 to {MAX_REPLY_SYNTHESIS_CONCURRENCY}")
    identity = identity or id_value()
    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(publish_heartbeats(sessions, tts_configured=tts.configured,
                                                 model_configured=selector is not None, identity=identity, finalize=False))
            for _ in range(reply_concurrency):
                group.create_task(synthesize(sessions, tts, media, "reply"))
            group.create_task(synthesize(sessions, tts, media, "narration"))
            group.create_task(classify_comments(sessions, selector))
            readers = set()
            loop = asyncio.get_running_loop()
            next_stop_reconciliation = loop.time()
            while True:
                if loop.time() >= next_stop_reconciliation:
                    await worker_db(sessions, reconcile_expired_stops)
                    next_stop_reconciliation = loop.time() + SOURCE_MAINTENANCE_INTERVAL
                readers = {task for task in readers if not task.done()}
                if len(readers) < 32:
                    subscription = await worker_db(sessions, claim_source)
                    if subscription:
                        readers.add(group.create_task(read_source(sessions, adapter, subscription, model_available=selector is not None)))
                        continue
                await asyncio.sleep(0.25)
    finally:
        await finalize_heartbeat(sessions, identity)


def main():
    try:
        reply_concurrency = parse_reply_synthesis_concurrency(os.getenv(REPLY_SYNTHESIS_CONCURRENCY_ENV))
    except ValueError as error:
        raise SystemExit(str(error)) from None
    source = SourceConfig.from_env()
    if not source:
        raise SystemExit("Configure ZBZS_DOUYINLIVE_HTTP_URL, ZBZS_DOUYINLIVE_WS_URL and ZBZS_DOUYINLIVE_API_KEY")
    settings = Settings.from_env()
    settings.validate()
    engine = create_engine_for(settings)
    with sessionmaker(engine)() as db:
        load_overrides(db)
    adapter = DouyinLiveAdapter(source.http_url, source.ws_url, source.api_key, timestamp_unit=source.timestamp_unit,
                                timestamp_field=source.timestamp_field)
    try:
        selector = ModelSelectorRouter.from_env()
        if not selector.configured:
            selector = None
        speech = TTSRouter.from_env()
        asyncio.run(run_worker(sessionmaker(engine), adapter, speech, media_directory(), selector,
                               identity=os.getenv("ZBZS_LAUNCH_WORKER_ID"), reply_concurrency=reply_concurrency))
    except KeyboardInterrupt:
        pass
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
