import asyncio
import logging
from datetime import timedelta

from sqlalchemy.exc import SQLAlchemyError

from .db import new_id, utc_now
from .runtime_models import RuntimeWorker


HEARTBEAT_INTERVAL = 2.0
WORKER_STALE_AFTER = timedelta(seconds=8)
logger = logging.getLogger(__name__)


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
                row = db.get(RuntimeWorker, identity)
                if row:
                    row.seen_at = utc_now()
    finally:
        try:
            with sessions.begin() as db:
                row = db.get(RuntimeWorker, identity)
                if row:
                    row.stopped_at = utc_now()
        except SQLAlchemyError:
            logger.warning("worker_shutdown_heartbeat_unavailable")
