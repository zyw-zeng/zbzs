"""Calculate how long the current account and room authorizations overlap."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from .db import as_utc, iso


MAX_PLANNED_MINUTES = 2147483647


@dataclass(frozen=True, slots=True)
class AuthorizationWindow:
    account_valid_until: datetime
    room_valid_until: datetime | None
    valid_until: datetime
    limiting_factor: Literal["account", "room", "both"]

    def to_dict(self) -> dict[str, str | None]:
        return {
            "account_valid_until": self.account_valid_until.isoformat(),
            "room_valid_until": self.room_valid_until.isoformat() if self.room_valid_until else None,
            "effective_valid_until": self.valid_until.isoformat(),
            "limiting_factor": self.limiting_factor,
        }


def authorization_window(account_until: datetime | None, room_until: datetime | None) -> AuthorizationWindow | None:
    if account_until is None:
        return None
    account = as_utc(account_until)
    room = as_utc(room_until) if room_until is not None else None
    if room is None or account < room:
        return AuthorizationWindow(account, room, account, "account")
    return AuthorizationWindow(account, room, room, "both" if account == room else "room")


def authorization_plan(window: AuthorizationWindow | None, now: datetime, minutes: int) -> dict:
    starts_at = as_utc(now)
    ends_at = starts_at + timedelta(minutes=minutes)
    coverage = "unavailable"
    if window is not None:
        coverage = "covered" if window.valid_until > ends_at else "expires_by_plan_end"
    return {"minutes": minutes, "starts_at": iso(starts_at), "ends_at": iso(ends_at), "coverage": coverage}
