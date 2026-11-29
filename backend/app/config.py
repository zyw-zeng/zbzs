import os
from dataclasses import dataclass


REPLY_SYNTHESIS_CONCURRENCY_ENV = "ZBZS_REPLY_SYNTHESIS_CONCURRENCY"
DEFAULT_REPLY_SYNTHESIS_CONCURRENCY = 1
MAX_REPLY_SYNTHESIS_CONCURRENCY = 8


def parse_reply_synthesis_concurrency(value: str | None) -> int:
    raw = (value or "").strip()
    if not raw:
        return DEFAULT_REPLY_SYNTHESIS_CONCURRENCY
    if len(raw) == 1 and raw.isascii() and raw.isdecimal():
        count = int(raw)
        if 1 <= count <= MAX_REPLY_SYNTHESIS_CONCURRENCY:
            return count
    raise ValueError(f"{REPLY_SYNTHESIS_CONCURRENCY_ENV} 须设置为 1 至 {MAX_REPLY_SYNTHESIS_CONCURRENCY} 的整数，"
                     f"留空使用默认值 {DEFAULT_REPLY_SYNTHESIS_CONCURRENCY}。")


def flag(name: str) -> bool:
    return os.getenv(name, "").lower() in {"1", "true", "yes"}


@dataclass(frozen=True)
class Settings:
    database_url: str = "sqlite+pysqlite:///./zbzs.db"
    signing_key: str = ""
    bootstrap_admin_username: str = ""
    bootstrap_admin_password: str = ""
    dev_mode: bool = False
    demo_grants: bool = False
    fixture_source: bool = False
    demo_room_key: str = "demo-room"
    access_seconds: int = 900
    refresh_seconds: int = 604800
    device_seconds: int = 600

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.getenv("ZBZS_DATABASE_URL", cls.database_url),
            signing_key=os.getenv("ZBZS_SIGNING_KEY", ""),
            bootstrap_admin_username=os.getenv("ZBZS_BOOTSTRAP_ADMIN_USERNAME", ""),
            bootstrap_admin_password=os.getenv("ZBZS_BOOTSTRAP_ADMIN_PASSWORD", ""),
            dev_mode=flag("ZBZS_DEV_MODE"),
            demo_grants=flag("ZBZS_DEMO_GRANTS"),
            fixture_source=flag("ZBZS_FIXTURE_SOURCE"),
            demo_room_key=os.getenv("ZBZS_DEMO_ROOM_KEY", cls.demo_room_key),
        )

    def validate(self) -> None:
        if len(self.signing_key.encode()) < 32:
            raise RuntimeError("ZBZS_SIGNING_KEY must contain at least 32 bytes")
        if (self.demo_grants or self.fixture_source) and not self.dev_mode:
            raise RuntimeError("Demo grants and fixture input require ZBZS_DEV_MODE")
        if bool(self.bootstrap_admin_username) != bool(self.bootstrap_admin_password):
            raise RuntimeError("Both bootstrap admin settings are required")
        if self.bootstrap_admin_password and len(self.bootstrap_admin_password) < 12:
            raise RuntimeError("Bootstrap admin password must be at least 12 characters")


def database_url(value: str) -> str:
    if value.startswith("postgresql://"):
        return value.replace("postgresql://", "postgresql+psycopg://", 1)
    return value
