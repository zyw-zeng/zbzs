"""Reply latency statistics based on the first valid device playback receipt."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from .runtime_contracts import utc
from .runtime_models import CommentEvent, LiveSession, PlaybackReceipt, PlaybackTask


SOURCES = ("douyinlive", "fixture")
SHANGHAI = ZoneInfo("Asia/Shanghai")
MILLISECOND = timedelta(milliseconds=1)


class ReplyLatency:
    def __init__(self):
        self.reply_tasks = 0
        self.expired_without_play_count = 0
        self.samples: Counter[int] = Counter()

    def add(self, status: str, latency_ms: int | None) -> None:
        self.reply_tasks += 1
        if latency_ms is not None:
            self.samples[latency_ms] += 1
        elif status == "expired":
            self.expired_without_play_count += 1

    def item(self, source: str) -> dict:
        sample_count = self.samples.total()
        p50, p95 = self.percentiles(sample_count)
        return {
            "source": source, "reply_tasks": self.reply_tasks, "sample_count": sample_count,
            "expired_without_play_count": self.expired_without_play_count, "p50_ms": p50, "p95_ms": p95,
        }

    def percentiles(self, count: int) -> tuple[int | None, int | None]:
        # Nearest rank uses ceil(p * N) and never interpolates between observed values.
        median_rank = (count + 1) // 2
        p95_rank = (95 * count + 99) // 100
        seen = 0
        median = None
        for milliseconds, frequency in sorted(self.samples.items()):
            seen += frequency
            if median is None and seen >= median_rank:
                median = milliseconds
            if seen >= p95_rank:
                return median, milliseconds
        return None, None


def valid_playing_receipt(received_floor=CommentEvent.received_at):
    return and_(
        PlaybackReceipt.status == "playing",
        PlaybackReceipt.received_at >= received_floor,
        PlaybackReceipt.received_at < PlaybackTask.expires_at,
    )


def has_device_completion(as_of):
    completed_receipt = select(PlaybackReceipt.task_id).where(
        PlaybackReceipt.task_id == PlaybackTask.id, PlaybackReceipt.status == "completed",
        PlaybackReceipt.device_id == func.coalesce(PlaybackTask.delivery_device_id, LiveSession.device_id),
        PlaybackReceipt.received_at >= func.coalesce(PlaybackTask.dispatched_at, PlaybackTask.created_at),
        PlaybackReceipt.received_at <= as_of,
    ).correlate(PlaybackTask, LiveSession).exists()
    return and_(PlaybackTask.created_at <= as_of, completed_receipt)


def _reply_attempts(db: Session, now: datetime, *scope, played_after: datetime | None = None):
    first_play = (
        select(func.min(PlaybackReceipt.received_at))
        .where(
            PlaybackReceipt.task_id == PlaybackTask.id, valid_playing_receipt(),
            PlaybackReceipt.device_id == func.coalesce(PlaybackTask.delivery_device_id, LiveSession.device_id),
            PlaybackReceipt.received_at >= func.coalesce(PlaybackTask.dispatched_at, PlaybackTask.created_at),
            PlaybackReceipt.received_at <= now,
        )
        .correlate(LiveSession, PlaybackTask, CommentEvent)
        .scalar_subquery()
    )
    query = (
        select(LiveSession.id, LiveSession.source, LiveSession.started_at, PlaybackTask.status,
               CommentEvent.received_at, first_play)
        .select_from(LiveSession)
        .join(PlaybackTask, PlaybackTask.session_id == LiveSession.id)
        .join(CommentEvent, and_(
            CommentEvent.id == PlaybackTask.comment_id, CommentEvent.session_id == LiveSession.id,
            CommentEvent.source == LiveSession.source,
        ))
        .where(
            LiveSession.mode == "attended", LiveSession.source.in_(SOURCES), LiveSession.started_at <= now,
            PlaybackTask.kind == "reply", PlaybackTask.created_at <= now,
            CommentEvent.decision != "shadow", CommentEvent.received_at <= now, *scope,
        )
    )
    if played_after is not None:
        # Filter after MIN so a repeated playing receipt cannot move the first start into the window.
        query = query.where(PlaybackTask.expires_at > played_after, first_play > played_after)
    with db.execute(query.execution_options(yield_per=512)) as rows:
        for scene_id, source, started_at, status, received_at, played_at in rows:
            played_at = utc(played_at) if played_at is not None else None
            latency_ms = (played_at - utc(received_at)) // MILLISECOND if played_at is not None else None
            yield scene_id, source, utc(started_at), status, latency_ms, played_at


def recent_slow_replies(db: Session, now: datetime, since: datetime, budget_ms: int) -> dict[str, tuple[int, datetime]]:
    rows = _reply_attempts(db, now, LiveSession.source == "douyinlive", played_after=since)
    findings = {}
    for scene_id, _, _, _, latency_ms, played_at in rows:
        if latency_ms is not None and latency_ms > budget_ms:
            count, latest = findings.get(scene_id, (0, played_at))
            findings[scene_id] = count + 1, max(latest, played_at)
    return findings


def playback_latency_report(db: Session, now: datetime, start: datetime, end: datetime,
                            workspace_id: str | None, room_id: str | None, *, source: str | None = None,
                            scene_owner=None) -> dict:
    scope = [LiveSession.started_at >= start, LiveSession.started_at < end]
    if scene_owner is not None:
        scope.append(scene_owner)
    elif workspace_id is not None:
        scope.append(LiveSession.workspace_id == workspace_id)
    if room_id is not None:
        scope.append(LiveSession.room_id == room_id)
    if source is not None:
        scope.append(LiveSession.source == source)
    sources = (source,) if source is not None else SOURCES
    totals = {key: ReplyLatency() for key in sources}
    days = defaultdict(lambda: defaultdict(ReplyLatency))
    for _, key, started_at, status, latency_ms, _ in _reply_attempts(db, now, *scope):
        totals[key].add(status, latency_ms)
        days[started_at.astimezone(SHANGHAI).date()][key].add(status, latency_ms)
    return {
        "items": [totals[key].item(key) for key in sources],
        "days": [{"day": day.isoformat(), "items": [groups[key].item(key) for key in sources if key in groups]}
                 for day, groups in sorted(days.items())],
    }


def scene_reply_latency(db: Session, scene: LiveSession, now: datetime) -> dict | None:
    if scene.mode != "attended" or scene.source not in SOURCES or not scene.started_at or utc(scene.started_at) > now:
        return None
    result = ReplyLatency()
    for _, _, _, status, latency_ms, _ in _reply_attempts(
        db, now, LiveSession.id == scene.id, LiveSession.workspace_id == scene.workspace_id,
    ):
        result.add(status, latency_ms)
    return result.item(scene.source)
