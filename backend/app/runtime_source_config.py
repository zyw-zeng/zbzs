import os
from dataclasses import dataclass


@dataclass(frozen=True)
class SourceConfig:
    http_url: str
    ws_url: str
    api_key: str
    timestamp_unit: str | None
    timestamp_field: str

    @classmethod
    def from_env(cls):
        values = [os.getenv(name, "").strip() for name in (
            "ZBZS_DOUYINLIVE_HTTP_URL", "ZBZS_DOUYINLIVE_WS_URL", "ZBZS_DOUYINLIVE_API_KEY",
        )]
        if not any(values):
            return None
        if not all(values):
            raise RuntimeError("Configure all three ZBZS_DOUYINLIVE connection settings together")
        unit = os.getenv("ZBZS_DOUYINLIVE_TIMESTAMP_UNIT", "").strip() or None
        field = os.getenv("ZBZS_DOUYINLIVE_TIMESTAMP_FIELD", "common.createTime").strip()
        if unit not in (None, "seconds", "milliseconds") or field not in ("common.createTime", "eventTime"):
            raise RuntimeError("Unsupported douyinLive timestamp field or unit")
        return cls(*values, unit, field)
