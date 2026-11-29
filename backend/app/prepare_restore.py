"""Fence the old runtime in a restored PostgreSQL database before starting service."""

import argparse
import json
import os
import sys
from datetime import datetime

from alembic.util.exc import CommandError
from sqlalchemy import and_, delete, func, inspect, select, true, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .config import Settings
from .db import create_engine_for, utc_now
from .models import AuthSession
from .ops_alert_state import OpsAlertEvent
from .runtime import OCCUPIED, invalidate
from .runtime_contracts import BACKUP_RESTORED, OPEN_TASKS
from .runtime_models import CommentEvent, DeviceSignal, LiveSession, PlaybackTask, RuntimeWorker
from .schema import current_revision


RESTORE_LOCK_KEY = 0x5A425A5352535452


def prepare_runtime(db: Session, now: datetime, *, apply: bool) -> dict[str, int]:
    scene_scope = LiveSession.status.in_(("ready", *OCCUPIED))
    scene_ids = select(LiveSession.id).where(scene_scope)
    auth_scope = AuthSession.revoked_at.is_(None)
    task_scope = and_(PlaybackTask.session_id.in_(scene_ids), PlaybackTask.status.in_(OPEN_TASKS))
    model_scope = and_(CommentEvent.session_id.in_(scene_ids),
                       CommentEvent.decision.in_(("model_pending", "model_running")))
    worker_scope = RuntimeWorker.stopped_at.is_(None)
    notification_scope = OpsAlertEvent.resolved_at.is_(None)
    scopes = {
        "auth_sessions": (AuthSession, auth_scope),
        "live_sessions": (LiveSession, scene_scope),
        "playback_tasks": (PlaybackTask, task_scope),
        "model_decisions": (CommentEvent, model_scope),
        "device_signals": (DeviceSignal, true()),
        "worker_heartbeats": (RuntimeWorker, worker_scope),
        "notification_episodes": (OpsAlertEvent, notification_scope),
    }
    counts = {key: db.scalar(select(func.count()).select_from(model).where(scope))
              for key, (model, scope) in scopes.items()}
    if not apply:
        return counts

    db.execute(update(AuthSession).where(auth_scope).values(revoked_at=now))
    db.execute(update(PlaybackTask).where(task_scope).values(generation_worker=None, generation_expires_at=None))
    db.execute(update(CommentEvent).where(model_scope).values(model_owner=None, model_deadline=None))
    for scene in db.scalars(select(LiveSession).where(scene_scope).order_by(LiveSession.id).with_for_update()):
        invalidate(db, scene, "interrupted", reason=BACKUP_RESTORED)
        scene.ended_at = now
        scene.stop_confirmation = None
        scene.narration_enabled = False
        scene.narration_next_at = None
        scene.transfer_ready_at = None
    db.execute(delete(DeviceSignal))
    db.execute(update(RuntimeWorker).where(worker_scope).values(stopped_at=now))
    db.execute(update(OpsAlertEvent).where(notification_scope).values(resolved_at=now, claim_id=None, claim_expires_at=None))
    return counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.prepare_restore", description="启动服务前清理恢复数据库中的旧运行状态。")
    parser.add_argument("--expect-database", required=True, help="预期恢复目标的 PostgreSQL 数据库名")
    parser.add_argument("--apply", action="store_true", help="执行变更，默认只统计")
    args = parser.parse_args(argv)
    database_url = os.getenv("ZBZS_DATABASE_URL", "").strip()
    try:
        target = make_url(database_url)
    except (SQLAlchemyError, ValueError):
        target = None
    if target is None or target.drivername not in {"postgresql", "postgresql+psycopg"} or not target.database:
        print("恢复准备需要显式配置 PostgreSQL 的 ZBZS_DATABASE_URL。", file=sys.stderr)
        return 2

    try:
        engine = create_engine_for(Settings(database_url=database_url))
        try:
            with Session(engine) as db, db.begin():
                if db.scalar(select(func.current_database())) != args.expect_database:
                    print("数据库名与 --expect-database 不一致。", file=sys.stderr)
                    return 2
                connection = db.connection()
                if not inspect(connection).has_table("alembic_version") or not current_revision(connection):
                    print("目标数据库尚未迁移到当前版本。", file=sys.stderr)
                    return 2
                if args.apply:
                    db.execute(select(func.pg_advisory_xact_lock(RESTORE_LOCK_KEY)))
                counts = prepare_runtime(db, utc_now(), apply=args.apply)
        finally:
            engine.dispose()
    except (SQLAlchemyError, ValueError, OSError, ImportError, CommandError):
        print("恢复准备未完成，请核对目标数据库连接、权限及迁移记录。", file=sys.stderr)
        return 2

    print(json.dumps({"status": "applied" if args.apply else "preview", "counts": counts}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
