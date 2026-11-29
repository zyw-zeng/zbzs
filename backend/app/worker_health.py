import asyncio
import logging
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from .db import new_id, reserve_sqlite_writer, utc_now
from .runtime_models import RuntimeWorker


HEARTBEAT_INTERVAL = 2.0
WORKER_STALE_AFTER = timedelta(seconds=8)
logger = logging.getLogger(__name__)


def fresh_worker_capabilities(db, now) -> tuple[bool, bool]:
    online, tts_configured = db.execute(
        select(func.count(), func.count().filter(RuntimeWorker.tts_configured.is_(True)))
        .select_from(RuntimeWorker)
        .where(RuntimeWorker.stopped_at.is_(None), RuntimeWorker.seen_at > now - WORKER_STALE_AFTER,
               RuntimeWorker.seen_at <= now)
    ).one()
    return bool(online), bool(tts_configured)


async def publish_heartbeats(sessions, *, tts_configured: bool, model_configured: bool, identity: str | None = None) -> None:
    identity = identity or new_id()
    started = utc_now()
    with sessions.begin() as db:
        db.add(RuntimeWorker(id=identity, started_at=started, seen_at=started,
                             tts_configured=tts_configured, model_configured=model_configured))
    try:
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            with sessions.begin() as db:
                reserve_sqlite_writer(db)
                row = db.get(RuntimeWorker, identity)
                if row:
                    row.seen_at = utc_now()
    finally:
        try:
            with sessions.begin() as db:
                reserve_sqlite_writer(db)
                row = db.get(RuntimeWorker, identity)
                if row:
                    row.stopped_at = utc_now()
        except SQLAlchemyError:
            logger.warning("worker_shutdown_heartbeat_unavailable")
