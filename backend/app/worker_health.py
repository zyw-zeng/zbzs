import asyncio
import logging
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from .db import new_id, utc_now
from .runtime_models import RuntimeWorker
from .worker_db import worker_db, worker_transaction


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


def start_heartbeat(sessions, identity, tts_configured, model_configured):
    with worker_transaction(sessions) as db:
        started = utc_now()
        db.add(RuntimeWorker(id=identity, started_at=started, seen_at=started,
                             tts_configured=tts_configured, model_configured=model_configured))
    return True


def write_heartbeat(sessions, identity, *, stopped=False):
    with worker_transaction(sessions) as db:
        row = db.get(RuntimeWorker, identity, with_for_update=True)
        if row:
            if stopped:
                row.stopped_at = utc_now()
            else:
                row.seen_at = utc_now()


async def finalize_heartbeat(sessions, identity):
    try:
        await worker_db(sessions, write_heartbeat, identity, stopped=True)
    except SQLAlchemyError:
        logger.warning("worker_shutdown_heartbeat_unavailable")


async def publish_heartbeats(sessions, *, tts_configured: bool, model_configured: bool, identity: str | None = None,
                             finalize: bool = True) -> None:
    identity = identity or new_id()
    try:
        while not await worker_db(sessions, start_heartbeat, identity, tts_configured, model_configured):
            await asyncio.sleep(HEARTBEAT_INTERVAL)
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            await worker_db(sessions, write_heartbeat, identity)
    finally:
        if finalize:
            await finalize_heartbeat(sessions, identity)
