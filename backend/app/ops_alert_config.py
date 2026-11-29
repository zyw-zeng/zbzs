"""Validate the optional operator-owned alert receiver."""

import os
import re
from dataclasses import dataclass, field
from datetime import time
from urllib.parse import urlsplit


@dataclass(frozen=True, slots=True)
class AlertWebhook:
    url: str = field(repr=False)
    token: str = field(repr=False)


def load_alert_webhook(*, dev_mode: bool, environment=None) -> AlertWebhook | None:
    env = os.environ if environment is None else environment
    raw_url = env.get("ZBZS_OPS_ALERT_WEBHOOK_URL", "").strip()
    raw_token = env.get("ZBZS_OPS_ALERT_WEBHOOK_TOKEN", "")
    token = raw_token.strip()
    if not raw_url and not token:
        return None
    try:
        url = urlsplit(raw_url)
        port = url.port
    except ValueError:
        raise ValueError("告警接收地址无效。") from None
    loopback = dev_mode and url.scheme == "http" and url.hostname in {"127.0.0.1", "::1"}
    if (url.scheme != "https" and not loopback or not url.hostname or url.username is not None
            or url.password is not None or url.fragment or any(character.isspace() for character in raw_url)
            or port is not None and not 1 <= port <= 65535):
        raise ValueError("告警接收地址须为有效的 HTTPS 地址。")
    if any(not 33 <= ord(character) <= 126 for character in token) or any(c in raw_token for c in "\r\n"):
        raise ValueError("告警接收凭据格式无效。")
    return AlertWebhook(raw_url, token)


def load_renewal_time(environment=None) -> time | None:
    env = os.environ if environment is None else environment
    value = env.get("ZBZS_OPS_RENEWAL_REMINDER_TIME", "").strip()
    if not value:
        return None
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        raise ValueError("ZBZS_OPS_RENEWAL_REMINDER_TIME 须填写北京时间 HH:MM，留空关闭续期提醒。")
    return time.fromisoformat(value)


def delivery_status(*, dev_mode: bool, source_configured: bool, renewals_configured: bool = False) -> str:
    if not source_configured and not renewals_configured:
        return "unconfigured"
    try:
        config = load_alert_webhook(dev_mode=dev_mode)
    except ValueError:
        return "invalid"
    return "configured" if config else "unconfigured"
