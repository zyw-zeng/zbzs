"""Read-only prerequisites and optional downstream checks for authorized field trials."""

import argparse
import asyncio
import json
import os
import re
from contextlib import aclosing
from pathlib import Path
from uuid import UUID

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .adapters.douyinlive import CommentCandidate, DouyinLiveAdapter, RoomStatus, SourceUnavailable
from .config import Settings
from .db import as_utc, create_engine_for, iso, utc_now
from .models import Entitlement, Membership, Room, User, VoiceProfile, WorkspaceSettings, get_active_room_grant
from .runtime_models import RuntimeWorker
from .runtime_source_config import SourceConfig
from .security import normalize_username
from .worker_health import WORKER_STALE_AFTER


def options_for_check(argv):
    parser = argparse.ArgumentParser(prog="python -m app.preflight", description="只读检查已授权房间的现场联调条件。")
    parser.add_argument("--workspace", required=True, help="工作区 UUID 或商户所有者账号")
    parser.add_argument("--room-key", required=True, help="已录入授权的网页房间标识")
    parser.add_argument("--mode", choices=("shadow", "attended"), default="shadow")
    parser.add_argument("--probe-source", action="store_true", help="调用已授权房间的下游状态接口")
    parser.add_argument("--observe-seconds", type=int, help="连接下游观察评论，最长 30 秒")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,79}", args.room_key):
        parser.error("请提供网页房间标识")
    if args.observe_seconds is not None and not 1 <= args.observe_seconds <= 30:
        parser.error("观察秒数须在 1–30 之间")
    return args


def read_workspace(db, workspace):
    try:
        return str(UUID(workspace))
    except ValueError:
        items = list(db.scalars(select(Membership.workspace_id).join(User, User.id == Membership.user_id).where(
            User.username == normalize_username(workspace), User.role == "merchant", Membership.role == "owner",
        ).limit(2)))
        return items[0] if len(items) == 1 else None


def database_checks(args, checks, now):
    database_url = os.getenv("ZBZS_DATABASE_URL", "").strip()
    if not database_url:
        checks["database"] = "missing"
        return
    try:
        engine = create_engine_for(Settings(database_url=database_url))
        try:
            if engine.dialect.name == "sqlite" and (not engine.url.database or not Path(engine.url.database).is_file()):
                checks["database"] = "missing"
                return
            with Session(engine) as db:
                config = Config()
                config.set_main_option("script_location", str(Path(__file__).resolve().parent.parent / "migrations"))
                revisions = ScriptDirectory.from_config(config).get_heads()
                if set(db.execute(text("SELECT version_num FROM alembic_version")).scalars()) != set(revisions):
                    checks["database"] = "migration_needed"
                    return
                checks["database"] = "ready"
                workspace_id = read_workspace(db, args.workspace)
                entitlement = db.get(Entitlement, workspace_id) if workspace_id else None
                grant = get_active_room_grant(db, workspace_id, args.room_key, now=now) if workspace_id else None
                if not entitlement or entitlement.disabled_at or as_utc(entitlement.valid_until) <= now or not grant:
                    checks["room_authorization"] = "missing"
                    return
                if args.mode == "attended" and not grant.allow_playback:
                    checks["room_authorization"] = "playback_forbidden"
                    return
                checks["room_authorization"] = "valid"
                room = db.scalar(select(Room.id).where(Room.workspace_id == workspace_id, Room.platform == "douyin",
                                                       Room.room_key == args.room_key))
                checks["room_binding"] = "ready" if room else "missing"
                workers = list(db.scalars(select(RuntimeWorker.tts_configured).where(
                    RuntimeWorker.stopped_at.is_(None), RuntimeWorker.seen_at > now - WORKER_STALE_AFTER,
                )))
                checks["worker"] = "online" if workers else "offline"
                if args.mode == "attended":
                    settings = db.get(WorkspaceSettings, workspace_id)
                    voice = db.get(VoiceProfile, settings.voice_profile_id) if settings and settings.voice_profile_id else None
                    checks["voice"] = "ready" if voice and voice.enabled and voice.workspace_id == workspace_id else "missing"
                    checks["tts"] = "configured" if any(workers) else "not_configured"
        finally:
            engine.dispose()
    except (SQLAlchemyError, ValueError, OSError, ImportError):
        checks["database"] = "unavailable"


async def inspect_source(adapter, args, checks):
    observation = None
    online = False
    try:
        probe = await adapter.probe(args.room_key)
        checks["source_probe"] = probe.status
        if not probe.online or not probe.platform_session_id or args.observe_seconds is None:
            return observation
        checks["source_observation"] = "no_comment"
        stream = adapter.events(args.room_key, confirmed_platform_session_id=probe.platform_session_id,
                                freshness_since=utc_now())
        async with aclosing(stream):
            async with asyncio.timeout(args.observe_seconds):
                async for event in stream:
                    if isinstance(event, RoomStatus):
                        if event.status != "online":
                            checks["source_observation"] = event.status
                            return observation
                        online = True
                    elif online and isinstance(event, CommentCandidate) and event.platform_session_id == probe.platform_session_id:
                        fresh = bool(event.fresh_for_playback and event.source_message_id and event.source_at)
                        observation = {"received_at": iso(event.received_at), "source_at": iso(event.source_at),
                                       "fresh_comment": fresh}
                        if args.mode == "shadow" or fresh:
                            checks["source_observation"] = "received"
                            return observation
                        checks["source_observation"] = "unverified_comment"
        checks["source_observation"] = "connection_closed"
    except TimeoutError:
        if checks["source_probe"] == "not_checked":
            checks["source_probe"] = "unavailable"
        elif not online:
            checks["source_observation"] = "not_confirmed"
    except (SourceUnavailable, ValueError):
        key = "source_probe" if checks["source_probe"] == "not_checked" else "source_observation"
        checks[key] = "unavailable"
    return observation


def main(argv=None) -> int:
    args = options_for_check(argv)
    checks = dict.fromkeys(("database", "room_authorization", "room_binding", "source", "timestamp", "worker",
                            "voice", "tts", "source_probe", "source_observation"), "not_checked")
    requirements = {"database": "ready", "room_authorization": "valid", "room_binding": "ready",
                    "source": "configured", "worker": "online"}
    if args.mode == "attended":
        requirements.update(timestamp="configured", voice="ready", tts="configured")
    now = utc_now()
    database_checks(args, checks, now)
    adapter = None
    try:
        settings = Settings.from_env()
        config = SourceConfig.from_env()
        if settings.fixture_source:
            checks["source"] = "fixture"
        elif config:
            adapter = DouyinLiveAdapter(config.http_url, config.ws_url, config.api_key,
                                        timestamp_unit=config.timestamp_unit, timestamp_field=config.timestamp_field)
            checks["source"] = "configured"
            checks["timestamp"] = "configured" if config.timestamp_unit else "missing"
        else:
            checks["source"] = "missing"
    except (RuntimeError, ValueError):
        checks["source"] = "invalid"
    observation = None
    if args.probe_source or args.observe_seconds is not None:
        requirements["source_probe"] = "online"
        if args.observe_seconds is not None:
            requirements["source_observation"] = "received"
        if adapter and checks["room_authorization"] == "valid" and checks["database"] == "ready":
            observation = asyncio.run(inspect_source(adapter, args, checks))
    ready = all(checks[name] == expected for name, expected in requirements.items())
    print(json.dumps({"as_of": iso(utc_now()), "mode": args.mode, "ready_for_field_check": ready,
                      "checks": checks, "observation": observation}, ensure_ascii=False))
    return 0 if ready else 2


if __name__ == "__main__":
    raise SystemExit(main())
