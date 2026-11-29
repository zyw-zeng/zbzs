from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo


WAITING_TASKS = ("queued", "generating", "ready")
IN_FLIGHT_TASKS = ("dispatched", "accepted", "playing")
OPEN_TASKS = WAITING_TASKS + IN_FLIGHT_TASKS
SIGNAL_TIMEOUT = timedelta(seconds=4)
DEVICE_TRANSFER_EVENT = "device_transferred"
VOICE_DISABLED = "voice_disabled"
PASSWORD_CHANGED = "password_changed"
BACKUP_RESTORED = "backup_restored"
AUDIO_FOCUS_INTERRUPTION_CODES = ("audio_focus_lost", "audio_focus_unavailable")
SESSION_STATUS_REASON_CODES = frozenset({
    "user_paused", "manual_takeover", "user_stopped", DEVICE_TRANSFER_EVENT,
    "device_disconnected", "device_heartbeat_timeout", "device_reconnected", "device_route_unavailable",
    "lease_expired", "usb_unavailable", *AUDIO_FOCUS_INTERRUPTION_CODES,
    "source_account_no_room", "source_disconnected", "source_ended", "source_lease_expired",
    "source_not_found", "source_offline", "source_unavailable", "source_unknown", "platform_session_changed",
    "access_revoked", "android_logout", "authorization_revoked", "disable", "entitlement_shortened",
    "installation_revoked", "reset-password", PASSWORD_CHANGED, BACKUP_RESTORED,
    "faq_withdrawn", "model_reply_invalidated", "narration_changed", "product_fact_changed", "reply_policy_blocked", VOICE_DISABLED,
})
_PLAYBACK_PROGRESS = {"dispatched": "accepted", "accepted": "playing", "playing": "completed"}
_INTERRUPTION_RECEIPTS = ("stopped", "expired", "failed")
RECEIPT_STATUSES = (*_PLAYBACK_PROGRESS.values(), *_INTERRUPTION_RECEIPTS)
TERMINAL_RECEIPT_STATUSES = ("completed", *_INTERRUPTION_RECEIPTS)
_RECEIPT_ERROR_CODES = {
    "stopped": ("stopped", "locally_disarmed", "already_started", *AUDIO_FOCUS_INTERRUPTION_CODES),
    "failed": ("device_busy", "media_or_usb_error"),
    "expired": ("expired",),
}


def safe_status_reason_code(code: str | None) -> str | None:
    return code if code in SESSION_STATUS_REASON_CODES else None


def safe_receipt_error_code(status: str, code: object) -> str | None:
    return code if isinstance(code, str) and code in _RECEIPT_ERROR_CODES.get(status, ()) else None


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def playback_dispatch_deadline(expires_at: datetime, duration_ms: int) -> datetime:
    return utc(expires_at) - timedelta(milliseconds=duration_ms + 500)


def report_window(now: datetime, days: int) -> tuple[datetime, datetime]:
    zone = ZoneInfo("Asia/Shanghai")
    today = utc(now).astimezone(zone).date()
    start = datetime.combine(today - timedelta(days=days - 1), time.min, zone)
    end = datetime.combine(today + timedelta(days=1), time.min, zone)
    return utc(start), utc(end)


def allows_receipt(current: str, incoming: str) -> bool:
    return current in _PLAYBACK_PROGRESS and (_PLAYBACK_PROGRESS[current] == incoming or incoming in _INTERRUPTION_RECEIPTS)
