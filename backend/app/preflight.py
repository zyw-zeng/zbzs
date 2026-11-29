"""Read-only prerequisites and optional downstream checks for authorized field trials."""

import argparse
import asyncio
import json
import os
import re
import sys
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import inspect, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .adapters.douyinlive import TIMESTAMP_PROXIMITY_SECONDS, CommentCandidate, DouyinLiveAdapter, RoomStatus, SourceUnavailable
from .authorization_window import AuthorizationWindow, authorization_plan, authorization_window
from .config import Settings
from .db import as_utc, create_engine_for, iso, start_background_call, utc_now
from .models import Entitlement, Membership, Room, User, VoiceProfile, WorkspaceSettings, get_active_room_grant
from .runtime_source_config import SourceConfig
from .schema import current_revision
from .security import normalize_username
from .worker_health import fresh_worker_capabilities


TIMESTAMP_SAMPLE_LIMIT = 20
TIMESTAMP_FIELDS = ("common.createTime", "eventTime")
TIMESTAMP_OUTCOMES = ("seconds", "milliseconds", "missing", "invalid", "outside_window", "ambiguous")
DATABASE_CHECKS = ("database", "room_authorization", "room_binding", "worker", "voice", "tts")
DATABASE_CHECK_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class RoomAuthorizationSnapshot:
    workspace_id: str
    room_id: str | None
    grant_id: str
    grant_revision: int
    window: AuthorizationWindow | None


class TimestampDiagnosis:
    def __init__(self):
        self.samples = 0
        self.fields = {field: dict.fromkeys(TIMESTAMP_OUTCOMES, 0) for field in TIMESTAMP_FIELDS}
        self.ids_present = 0
        self.message_ids: set[str] = set()

    @property
    def full(self) -> bool:
        return self.samples >= TIMESTAMP_SAMPLE_LIMIT

    def observe(self, event: CommentCandidate) -> None:
        if event.timestamp_evidence is None or self.full:
            return
        self.samples += 1
        for field, outcome in zip(TIMESTAMP_FIELDS, event.timestamp_evidence, strict=True):
            self.fields[field][outcome] += 1
        if event.source_message_id is not None:
            self.ids_present += 1
            self.message_ids.add(event.source_message_id)

    def result(self) -> dict:
        distinct = len(self.message_ids)
        return {"samples": self.samples, "proximity_seconds": TIMESTAMP_PROXIMITY_SECONDS, "fields": self.fields,
                "source_message_id": {"present": self.ids_present, "distinct": distinct,
                                      "duplicates": self.ids_present - distinct}}


def options_for_check(argv):
    parser = argparse.ArgumentParser(prog="python -m app.preflight", description="只读检查已授权房间的现场联调条件。")
    parser.add_argument("--workspace", required=True, help="工作区 UUID 或商户所有者账号")
    parser.add_argument("--room-key", required=True, help="已录入授权的网页房间标识")
    parser.add_argument("--mode", choices=("shadow", "attended"), default="shadow")
    parser.add_argument("--planned-minutes", type=int, help="检查自读取授权起至计划结束是否仍有效，填写正整数分钟")
    parser.add_argument("--probe-source", action="store_true", help="调用已授权房间的下游状态接口")
    parser.add_argument("--observe-seconds", type=int, help="连接下游观察评论，最长 30 秒")
    parser.add_argument("--diagnose-timestamps", action="store_true", help="观察同场评论并汇总候选时间字段，须指定观察时长")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,79}", args.room_key):
        parser.error("请提供网页房间标识")
    if args.observe_seconds is not None and not 1 <= args.observe_seconds <= 30:
        parser.error("观察秒数须在 1–30 之间")
    if args.planned_minutes is not None and args.planned_minutes < 1:
        parser.error("计划时长须为正整数分钟")
    if args.diagnose_timestamps and args.observe_seconds is None:
        parser.error("--diagnose-timestamps 需要 --observe-seconds")
    return args


def read_workspace(db, workspace):
    try:
        return str(UUID(workspace))
    except ValueError:
        items = list(db.scalars(select(Membership.workspace_id).join(User, User.id == Membership.user_id).where(
            User.username == normalize_username(workspace), User.role == "merchant", Membership.role == "owner",
        ).limit(2)))
        return items[0] if len(items) == 1 else None


def database_checks(args, checks, now) -> RoomAuthorizationSnapshot | None:
    def read():
        result = dict.fromkeys(DATABASE_CHECKS, "not_checked")
        return read_database_checks(args, result, now), result

    try:
        scope, result = start_background_call("zbzs-preflight-database", read).result(timeout=DATABASE_CHECK_TIMEOUT_SECONDS)
    except TimeoutError:
        checks.update(dict.fromkeys(DATABASE_CHECKS, "not_checked"), database="unavailable")
        return None
    window = scope.window if scope is not None else None
    if window is not None and window.valid_until <= utc_now():
        result.update(dict.fromkeys(DATABASE_CHECKS, "not_checked"), database="ready", room_authorization="missing")
        scope = None
    checks.update(result)
    return scope


def read_database_checks(args, checks, now) -> RoomAuthorizationSnapshot | None:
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
                if engine.dialect.name == "postgresql":
                    db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                connection = db.connection()
                if not inspect(connection).has_table("alembic_version") or not current_revision(connection):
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
                room_id = db.scalar(select(Room.id).where(Room.workspace_id == workspace_id, Room.platform == "douyin",
                                                           Room.room_key == args.room_key))
                checks["room_binding"] = "ready" if room_id else "missing"
                worker_online, tts_configured = fresh_worker_capabilities(db, now)
                checks["worker"] = "online" if worker_online else "offline"
                if args.mode == "attended":
                    settings = db.get(WorkspaceSettings, workspace_id)
                    voice = db.get(VoiceProfile, settings.voice_profile_id) if settings and settings.voice_profile_id else None
                    checks["voice"] = "ready" if voice and voice.enabled and voice.workspace_id == workspace_id else "missing"
                    checks["tts"] = "configured" if tts_configured else "not_configured"
                return RoomAuthorizationSnapshot(workspace_id, room_id, grant.id, grant.revision,
                                                 authorization_window(entitlement.valid_until, grant.valid_until))
        finally:
            engine.dispose()
    except (SQLAlchemyError, ValueError, OSError, ImportError):
        checks["database"] = "unavailable"


async def inspect_source(adapter, args, checks, *, probe_timeout: float | None = None,
                         diagnosis: TimestampDiagnosis | None = None, authorized_until: datetime | None = None):
    observation = None
    online = False
    loop = asyncio.get_running_loop()
    deadline = None if authorized_until is None else loop.time() + (authorized_until - utc_now()).total_seconds()

    def time_budget(seconds):
        if deadline is None:
            return seconds
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise TimeoutError
        return remaining if seconds is None else min(remaining, seconds)

    try:
        async with asyncio.timeout(time_budget(probe_timeout)):
            probe = await adapter.probe(args.room_key)
        checks["source_probe"] = probe.status
        if not probe.online or not probe.platform_session_id or args.observe_seconds is None:
            return observation
        checks["source_observation"] = "no_comment"
        options = {"timestamp_diagnostics": True} if diagnosis is not None else {}
        stream = adapter.events(args.room_key, confirmed_platform_session_id=probe.platform_session_id,
                                freshness_since=utc_now(), **options)
        async with aclosing(stream):
            async with asyncio.timeout(time_budget(args.observe_seconds)):
                async for event in stream:
                    if authorized_until is not None and utc_now() >= authorized_until:
                        raise TimeoutError
                    if isinstance(event, RoomStatus):
                        if event.status != "online":
                            checks["source_observation"] = event.status
                            return observation
                        online = True
                    elif online and isinstance(event, CommentCandidate) and event.platform_session_id == probe.platform_session_id:
                        if diagnosis is not None:
                            if event.timestamp_evidence is None:
                                if checks["source_observation"] == "no_comment":
                                    checks["source_observation"] = "unverified_comment"
                                continue
                            diagnosis.observe(event)
                        if checks["source_observation"] != "received":
                            fresh = event.is_fresh_at(utc_now())
                            observation = {"received_at": iso(event.received_at), "source_at": iso(event.source_at),
                                           "fresh_comment": fresh}
                            checks["source_observation"] = "received" if args.mode == "shadow" or fresh else "unverified_comment"
                        if checks["source_observation"] == "received" and (diagnosis is None or diagnosis.full):
                            return observation
        if checks["source_observation"] != "received":
            checks["source_observation"] = "connection_closed"
    except TimeoutError:
        if checks["source_probe"] == "not_checked":
            checks["source_probe"] = "unavailable"
        elif not online:
            checks["source_observation"] = "not_confirmed"
    except (SourceUnavailable, ValueError):
        key = "source_probe" if checks["source_probe"] == "not_checked" else "source_observation"
        if checks[key] != "received":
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
    started_at = utc_now()
    minutes = args.planned_minutes
    try:
        plan = authorization_plan(None, started_at, minutes) if minutes is not None else None
    except OverflowError:
        print("计划结束时间超出可用日期范围。", file=sys.stderr)
        return 2
    scope = database_checks(args, checks, started_at)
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
    diagnosis = TimestampDiagnosis() if args.diagnose_timestamps else None
    as_of = None
    if args.probe_source or args.observe_seconds is not None:
        requirements["source_probe"] = "online"
        if args.observe_seconds is not None:
            requirements["source_observation"] = "received"
        if adapter and scope is not None:
            observation = asyncio.run(inspect_source(
                adapter, args, checks, diagnosis=diagnosis, authorized_until=scope.window.valid_until if scope.window else None,
            ))
            confirmed = database_checks(args, checks, utc_now())
            as_of = utc_now()
            if confirmed != scope:
                status = "authorization_changed" if checks["database"] == "ready" else "authorization_unconfirmed"
                checks["source_probe"] = status
                if args.observe_seconds is not None:
                    checks["source_observation"] = status
                observation = None
                if diagnosis is not None:
                    diagnosis = TimestampDiagnosis()
            scope = confirmed
    window = scope.window if scope is not None else None
    ready = all(checks[name] == expected for name, expected in requirements.items())
    result = {"as_of": iso(as_of if as_of is not None else utc_now()), "mode": args.mode,
              "checks": checks, "observation": observation, "authorization_window": window.to_dict() if window else None}
    if plan is not None:
        result["plan"] = authorization_plan(window, started_at, minutes) if window is not None else plan
        ready = ready and result["plan"]["coverage"] == "covered"
    result["ready_for_field_check"] = ready
    if diagnosis is not None:
        result["timestamp_evidence"] = diagnosis.result()
    print(json.dumps(result, ensure_ascii=False))
    return 0 if ready else 2


if __name__ == "__main__":
    raise SystemExit(main())
