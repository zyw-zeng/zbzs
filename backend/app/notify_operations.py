"""Observe live operations or deliver their alerts independently of the worker."""

import argparse
import json
import os
import sys
from asyncio import run, sleep, timeout
from collections import Counter
from datetime import time
from pathlib import Path

import httpx
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .config import Settings
from .db import create_engine_for, utc_now
from .ops_alert_config import AlertWebhook, load_alert_webhook, load_renewal_time
from .ops_alert_state import AlertDelivery, claim_alert, collect_active_alerts, count_due_renewals, scan_alerts, settle_alert
from .runtime_source_config import SourceConfig
from .schema import current_revision


DELIVERIES_PER_CYCLE = 20
DELIVERY_TIMEOUT = 5
DATABASE_FAILURE = "无法读取或更新告警状态，请核对数据库连接和迁移。"


def options(argv):
    parser = argparse.ArgumentParser(prog="python -m app.notify_operations", description="观察运维告警或投递到已配置的接收服务。")
    parser.add_argument("--deliver", action="store_true", help="将当前告警加入投递并发送，默认只读预览")
    parser.add_argument("--watch", action="store_true", help="持续轮询，退出使用 Ctrl+C")
    parser.add_argument("--interval-seconds", type=int, default=15, help="持续轮询间隔，5 至 300 秒")
    args = parser.parse_args(argv)
    if not 5 <= args.interval_seconds <= 300:
        parser.error("轮询间隔须在 5 至 300 秒之间")
    return args


async def deliver_alert(client: httpx.AsyncClient, webhook: AlertWebhook, alert: AlertDelivery) -> bool:
    headers = {"Idempotency-Key": alert.event_id}
    if webhook.token:
        headers["Authorization"] = f"Bearer {webhook.token}"
    try:
        async with (timeout(DELIVERY_TIMEOUT),
                    client.stream("POST", webhook.url, headers=headers, json=alert.payload) as response):
            return response.is_success
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError):
        return False


def observe_alerts(engine: Engine, *, include_operations: bool = True, renewal_time: time | None = None) -> dict:
    now = utc_now()
    with Session(engine) as db:
        alerts = collect_active_alerts(db, now) if include_operations else []
        result = {"mode": "preview", "alerts": dict(Counter(item["code"] for item in alerts))}
        if renewal_time is not None:
            result["renewal_due_soon"] = count_due_renewals(db, now)
    return result


async def delivery_cycle(engine: Engine, client: httpx.AsyncClient, webhook: AlertWebhook, *,
                         include_operations: bool = True, renewal_time: time | None = None) -> dict:
    with Session(engine) as db, db.begin():
        scan_alerts(db, utc_now(), include_operations=include_operations, renewal_time=renewal_time)
    result = {"mode": "deliver", "attempted": 0, "accepted": 0, "retrying": 0}
    for _ in range(DELIVERIES_PER_CYCLE):
        with Session(engine) as db, db.begin():
            alert = claim_alert(db, utc_now(), include_operations=include_operations,
                                include_renewals=renewal_time is not None)
        if alert is None:
            break
        result["attempted"] += 1
        accepted = await deliver_alert(client, webhook, alert)
        with Session(engine) as db, db.begin():
            if settle_alert(db, alert, utc_now(), delivered=accepted):
                result["accepted" if accepted else "retrying"] += 1
    return result


async def notification_loop(engine: Engine, args, webhook: AlertWebhook | None, *,
                            include_operations: bool, renewal_time: time | None) -> int:
    scope = {"include_operations": include_operations, "renewal_time": renewal_time}
    async with httpx.AsyncClient(timeout=DELIVERY_TIMEOUT, follow_redirects=False, trust_env=False) as client:
        while True:
            try:
                result = await delivery_cycle(engine, client, webhook, **scope) if webhook else observe_alerts(engine, **scope)
            except SQLAlchemyError:
                if not args.watch:
                    raise
                print(DATABASE_FAILURE, file=sys.stderr, flush=True)
            else:
                print(json.dumps(result, ensure_ascii=False), flush=True)
                if not args.watch:
                    return 0 if not result.get("retrying") else 1
            await sleep(args.interval_seconds)


def main(argv=None) -> int:
    args = options(argv)
    if not os.getenv("ZBZS_DATABASE_URL", "").strip():
        print("运维告警需要显式配置目标数据库。", file=sys.stderr)
        return 2
    try:
        renewal_time = load_renewal_time()
    except ValueError as error:
        print(str(error), file=sys.stderr)
        renewal_time = None

    try:
        settings = Settings.from_env()
        try:
            include_operations = not settings.fixture_source and SourceConfig.from_env() is not None
        except RuntimeError:
            if renewal_time is None:
                raise
            include_operations = False
            print("评论来源配置无效，本次仅处理续期提醒。", file=sys.stderr)
        if not include_operations and renewal_time is None:
            print("运维告警需要配置实际评论来源或有效的续期提醒时点。", file=sys.stderr)
            return 2
        webhook = load_alert_webhook(dev_mode=settings.dev_mode) if args.deliver else None
        if args.deliver and webhook is None:
            print("请先配置告警接收地址。", file=sys.stderr)
            return 2
    except (RuntimeError, ValueError):
        print("告警运行配置无效，请核对来源和接收地址。", file=sys.stderr)
        return 2

    try:
        engine = create_engine_for(settings)
        try:
            if engine.dialect.name == "sqlite" and (not engine.url.database or not Path(engine.url.database).is_file()):
                print("运维告警需要已迁移的数据库文件。", file=sys.stderr)
                return 2
            with engine.connect() as db:
                if not current_revision(db):
                    print("请先迁移目标数据库。", file=sys.stderr)
                    return 2
            return run(notification_loop(engine, args, webhook, include_operations=include_operations, renewal_time=renewal_time))
        finally:
            engine.dispose()
    except KeyboardInterrupt:
        return 130
    except (SQLAlchemyError, OSError, ValueError, ImportError):
        print(DATABASE_FAILURE, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
