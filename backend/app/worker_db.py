"""Run the synchronous database units of the live worker without blocking its event loop."""

import asyncio
import logging
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import StaticPool

from .db import reserve_sqlite_writer


logger = logging.getLogger(__name__)
LOCK_TIMEOUT = text("SET LOCAL lock_timeout = '1500ms'")


@contextmanager
def worker_transaction(sessions, *, write=True):
    with sessions.begin() as db:
        if write:
            reserve_sqlite_writer(db)
        if db.get_bind().dialect.name == "postgresql":
            db.execute(LOCK_TIMEOUT)
        yield db


def _database_call(sessions, operation, args, kwargs):
    for _ in range(2):
        try:
            return operation(sessions, *args, **kwargs)
        except OperationalError as error:
            if getattr(error.orig, "sqlstate", None) != "55P03":
                raise
    logger.warning("worker_database_lock_timeout")
    return None


async def worker_db(sessions, operation, *args, **kwargs):
    if isinstance(sessions.kw["bind"].pool, StaticPool):
        # In-memory SQLite uses one physical connection for every session.
        return operation(sessions, *args, **kwargs)
    task = asyncio.create_task(asyncio.to_thread(_database_call, sessions, operation, args, kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Cancelled network work must not close a worker while its transaction is still running.
        await asyncio.gather(task, return_exceptions=True)
        raise
