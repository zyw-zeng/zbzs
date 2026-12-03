import hashlib
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, select, update

from .db import as_utc, iso, new_id, utc_now
from .models import NarrationLine, VoicePool, VoiceProfile, WorkspaceSettings
from .narration_generation import random_narration_line, split_segments
from .narration_models import NarrationScript, NarrationVersion
from .reply_decisions import is_evidence_current
from .runtime_models import CommentEvent, PlaybackTask


NARRATION_ORIGIN = "internal_narration"
MAX_NARRATION_MS = 12000
SHANGHAI = ZoneInfo("Asia/Shanghai")


def published_script(db, row):
    return db.execute(select(NarrationVersion, NarrationScript.published_at).join(NarrationScript, and_(
        NarrationVersion.script_id == NarrationScript.id,
        NarrationVersion.revision == NarrationScript.published_revision,
        NarrationVersion.workspace_id == NarrationScript.workspace_id,
        NarrationVersion.room_id == NarrationScript.room_id,
    )).where(NarrationScript.workspace_id == row.workspace_id, NarrationScript.room_id == row.room_id,
             NarrationScript.published_at.is_not(None))).one_or_none()


def publication_key(result) -> str | None:
    if result is None:
        return None
    version, publish_time = result
    return f"{version.id}:{iso(publish_time)}"


def enable_narration(db, row) -> bool:
    key = publication_key(published_script(db, row))
    if not key:
        return False
    if row.narration_publication != key:
        disable_narration(db, row)
        row.narration_position = 0
        row.narration_next_at = None
        row.narration_publication = key
    row.narration_enabled = True
    return True


def disable_narration(db, row) -> None:
    row.narration_enabled = False
    db.execute(update(PlaybackTask).where(
        PlaybackTask.session_id == row.id, PlaybackTask.kind == "narration",
        PlaybackTask.status.in_(("queued", "generating", "ready")),
    ).values(status="stopped"))


def narration_current(db, row) -> bool:
    return bool(row.narration_publication and publication_key(published_script(db, row)) == row.narration_publication)


def default_voice_is_enabled(db, workspace_id: str) -> bool:
    return default_voice(db, workspace_id) is not None


def default_voice(db, workspace_id: str) -> VoiceProfile | None:
    return db.scalar(select(VoiceProfile).join(WorkspaceSettings, and_(
        WorkspaceSettings.voice_profile_id == VoiceProfile.id,
        WorkspaceSettings.workspace_id == VoiceProfile.workspace_id,
    )).where(VoiceProfile.workspace_id == workspace_id, VoiceProfile.enabled.is_(True)))


def enabled_voice(db, workspace_id: str, voice_profile_id: str | None) -> VoiceProfile | VoicePool | None:
    if voice_profile_id is None:
        return None
    # 全局音色池优先
    pool = db.get(VoicePool, voice_profile_id)
    if pool is not None and pool.enabled:
        return pool
    # 回退到旧 per-workspace 音色
    return db.scalar(select(VoiceProfile).where(
        VoiceProfile.id == voice_profile_id, VoiceProfile.workspace_id == workspace_id,
        VoiceProfile.enabled.is_(True),
    ).execution_options(populate_existing=True))


def task_voice_available(db, row, task) -> bool:
    return ((row.source == "fixture" and task.voice_profile_id is None)
            or enabled_voice(db, row.workspace_id, task.voice_profile_id) is not None)


def current_task_content(db, row, task, now) -> bool:
    if task.kind == "reply":
        return is_evidence_current(db, row, task.comment_id, now)
    if task.kind != "narration":
        return False
    origin = db.get(CommentEvent, task.comment_id)
    return bool(origin and origin.source == NARRATION_ORIGIN and origin.evidence
                and origin.evidence.get("line_id"))


def _sentence_expires_at(now: datetime, window: dict[str, str] | None) -> datetime | None:
    now = as_utc(now)
    deadline = now + timedelta(seconds=20)
    if window is None:
        return deadline
    try:
        start = datetime.strptime(window["start"], "%H:%M").time()
        end = datetime.strptime(window["end"], "%H:%M").time()
    except (KeyError, TypeError, ValueError):
        return None
    if start == end:
        return None
    local = now.astimezone(SHANGHAI)
    clock = local.time()
    closing_day = local.date()
    if start < end:
        if not start <= clock < end:
            return None
    elif clock >= start:
        closing_day += timedelta(days=1)
    elif clock >= end:
        return None
    return min(deadline, as_utc(datetime.combine(closing_day, end, tzinfo=SHANGHAI)))


NARRATION_INTERVAL_SECONDS = 15


def prepare_sentence(db, row, now, media, fixture_audio, *, busy):
    if not row.narration_enabled or row.mode != "attended":
        return None
    if row.narration_next_at is not None and as_utc(row.narration_next_at) > now:
        return None
    existing = db.scalar(select(PlaybackTask.id).where(
        PlaybackTask.session_id == row.id, PlaybackTask.generation == row.generation,
        PlaybackTask.kind == "narration", PlaybackTask.status.in_(("queued", "generating", "ready")),
        PlaybackTask.expires_at > now,
    ).limit(1))
    if existing:
        return None
    settings = db.get(WorkspaceSettings, row.workspace_id)
    voice = enabled_voice(db, row.workspace_id, settings.voice_profile_id) if settings else None
    if voice is None:
        disable_narration(db, row)
        return None
    # 选择当前要播的话术行与段序
    segment_index = row.narration_segment or 0
    line = None
    if segment_index > 0 and row.narration_publication:
        current = db.scalar(select(NarrationLine).where(
            NarrationLine.id == row.narration_publication, NarrationLine.workspace_id == row.workspace_id,
            NarrationLine.enabled.is_(True),
        ))
        if current is not None and segment_index < len(split_segments(current.text)):
            line = current
        else:
            segment_index = 0
    if line is None:
        line = random_narration_line(db, row.workspace_id, exclude_id=row.narration_publication)
        segment_index = 0
    if line is None:
        disable_narration(db, row)
        return None
    segments = split_segments(line.text)
    text = segments[segment_index] if segment_index < len(segments) else line.text
    row.narration_publication = line.id
    row.narration_segment = segment_index
    expires_at = now + timedelta(seconds=20)
    origin = CommentEvent(id=new_id(), session_id=row.id, source=NARRATION_ORIGIN, received_at=now,
                          text="", decision="internal", evidence={"line_id": line.id, "segment": segment_index})
    task = PlaybackTask(id=new_id(), session_id=row.id, comment_id=origin.id, generation=row.generation,
                        delivery_device_id=row.device_id,
                        kind="narration", status="queued", answer=text,
                        faq_revision=0, config_revision=settings.revision, voice_profile_id=voice.id,
                        expires_at=expires_at, created_at=now,
                        audio_sha256="", audio_size=0, duration_ms=0)
    if row.source == "fixture":
        wav = fixture_audio()
        media.mkdir(parents=True, exist_ok=True)
        (media / f"{task.id}.wav").write_bytes(wav)
        task.audio_sha256, task.audio_size, task.duration_ms = hashlib.sha256(wav).hexdigest(), len(wav), 350
        task.audio_ready_at = utc_now()
        task.status = "ready"
    db.add_all((origin, task))
    return task


def finish_sentence(db, row, task, now) -> None:
    if task.kind != "narration":
        return
    line = db.get(NarrationLine, row.narration_publication)
    segments = split_segments(line.text) if line else [""]
    next_index = (row.narration_segment or 0) + 1
    if next_index < len(segments):
        # 段间不等待，立即准备下一段（弹幕回复可在段间插播）
        row.narration_segment = next_index
        row.narration_next_at = now
    else:
        row.narration_segment = 0
        row.narration_next_at = now + timedelta(seconds=NARRATION_INTERVAL_SECONDS)
