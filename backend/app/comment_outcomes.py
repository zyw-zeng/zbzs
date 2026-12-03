"""Count each observed comment once using persisted reply and playback evidence."""

from datetime import datetime

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from .playback_latency import SOURCES, has_device_completion
from .runtime_contracts import OPEN_TASKS
from .runtime_models import CommentEvent, LiveSession, PlaybackTask


OUTCOMES = ("played", "pending", "unplayed", "protected", "unmatched", "fallback", "ignored")
PROTECTED_REASONS = ("comment_complaint", "comment_private_data", "comment_safety")
UNMATCHED_REASONS = ("no_match", "model_abstained")


def comment_outcomes(db: Session, scenes, as_of: datetime, *, source: str | None = None) -> dict:
    if source is not None and source not in SOURCES:
        return {"items": []}
    sources = SOURCES if source is None else (source,)

    waiting = and_(LiveSession.status == "active", or_(
        and_(CommentEvent.decision.in_(("model_pending", "model_running")),
             CommentEvent.model_deadline > as_of, CommentEvent.model_generation == LiveSession.generation),
        and_(PlaybackTask.status.in_(OPEN_TASKS), PlaybackTask.expires_at > as_of,
             PlaybackTask.generation == LiveSession.generation),
    ))
    fallback = CommentEvent.reply_action == "fallback"
    bucket = case(
        (has_device_completion(as_of), "played"),
        (CommentEvent.reason_code.in_(PROTECTED_REASONS), "protected"),
        (waiting, "pending"),
        (and_(fallback, CommentEvent.reason_code.in_(UNMATCHED_REASONS)), "unmatched"),
        (fallback, "fallback"),
        (PlaybackTask.id.is_not(None), "unplayed"),
        else_="ignored",
    )
    classified = select(LiveSession.source, bucket.label("bucket")).select_from(scenes).join(
        LiveSession, LiveSession.id == scenes.c.id,
    ).join(CommentEvent, and_(CommentEvent.session_id == LiveSession.id, CommentEvent.source == LiveSession.source)).outerjoin(
        PlaybackTask, and_(PlaybackTask.comment_id == CommentEvent.id, PlaybackTask.session_id == LiveSession.id,
                           PlaybackTask.kind == "reply", PlaybackTask.created_at <= as_of),
    ).where(LiveSession.source.in_(sources), CommentEvent.received_at <= as_of).subquery()
    grouped = select(classified.c.source, classified.c.bucket, func.count()).group_by(classified.c.source, classified.c.bucket)
    items = {source: {"source": source, "received": 0, **dict.fromkeys(OUTCOMES, 0)} for source in sources}
    for source_name, outcome, count in db.execute(grouped):
        items[source_name][outcome] = count
        items[source_name]["received"] += count
    return {"items": list(items.values())}


def scene_comment_outcomes(db: Session, scene: LiveSession, as_of: datetime) -> dict:
    scope = select(LiveSession.id).where(LiveSession.id == scene.id).subquery()
    return comment_outcomes(db, scope, as_of, source=scene.source)
