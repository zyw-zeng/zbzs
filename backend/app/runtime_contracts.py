from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo


WAITING_TASKS = ("queued", "generating", "ready")
IN_FLIGHT_TASKS = ("dispatched", "accepted", "playing")
OPEN_TASKS = WAITING_TASKS + IN_FLIGHT_TASKS
SIGNAL_TIMEOUT = timedelta(seconds=4)
DEVICE_TRANSFER_EVENT = "device_transferred"
_PLAYBACK_PROGRESS = {"dispatched": "accepted", "accepted": "playing", "playing": "completed"}
_INTERRUPTION_RECEIPTS = ("stopped", "expired", "failed")
RECEIPT_STATUSES = (*_PLAYBACK_PROGRESS.values(), *_INTERRUPTION_RECEIPTS)


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def report_window(now: datetime, days: int) -> tuple[datetime, datetime]:
    zone = ZoneInfo("Asia/Shanghai")
    today = utc(now).astimezone(zone).date()
    start = datetime.combine(today - timedelta(days=days - 1), time.min, zone)
    end = datetime.combine(today + timedelta(days=1), time.min, zone)
    return utc(start), utc(end)


def allows_receipt(current: str, incoming: str) -> bool:
    return current in _PLAYBACK_PROGRESS and (_PLAYBACK_PROGRESS[current] == incoming or incoming in _INTERRUPTION_RECEIPTS)
