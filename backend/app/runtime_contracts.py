from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def report_window(now: datetime, days: int) -> tuple[datetime, datetime]:
    zone = ZoneInfo("Asia/Shanghai")
    today = utc(now).astimezone(zone).date()
    start = datetime.combine(today - timedelta(days=days - 1), time.min, zone)
    end = datetime.combine(today + timedelta(days=1), time.min, zone)
    return utc(start), utc(end)


def allows_receipt(current: str, incoming: str) -> bool:
    progress = {"dispatched": "accepted", "accepted": "playing", "playing": "completed"}
    return current in progress and (progress[current] == incoming or incoming in {"stopped", "expired", "failed"})
