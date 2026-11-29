"""Read one literal environment profile for the launcher and its child processes."""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from dotenv.parser import parse_stream
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from .adapters.douyinlive import _fixed_base
from .adapters.minimax import MINIMAX_ENDPOINT_ENV, minimax_endpoint
from .config import REPLY_SYNTHESIS_CONCURRENCY_ENV, parse_reply_synthesis_concurrency
from .contracts import ApiError
from .security import checked_username


class LaunchConfigError(ValueError):
    """A startup error whose message does not include profile values."""


@dataclass(frozen=True)
class LaunchConfig:
    mode: Literal["demo", "source"]
    database_kind: Literal["sqlite", "postgresql"]
    media_dir: Path
    dev_mode: bool
    environment: dict[str, str] = field(repr=False)
    sqlite_path: Path | None = None


def load_environment(env_file: Path | None, *, inherited: Mapping[str, str] | None = None) -> dict[str, str]:
    result = dict(os.environ if inherited is None else inherited)
    if env_file is None:
        return result
    seen = set()
    try:
        with env_file.open(encoding="utf-8-sig") as stream:
            for item in parse_stream(stream):
                line = item.original.line
                if item.error:
                    raise LaunchConfigError(f"启动配置第 {line} 行的赋值格式无效。")
                if item.key is None:
                    continue
                if not re.fullmatch(r"ZBZS_[A-Z0-9_]+", item.key) or item.value is None or "\x00" in item.value:
                    raise LaunchConfigError(f"启动配置第 {line} 行须为有效的 ZBZS_* 变量赋值。")
                if item.key in seen:
                    raise LaunchConfigError(f"启动配置第 {line} 行重复定义了 {item.key}。")
                seen.add(item.key)
                result[item.key] = item.value
    except FileNotFoundError:
        raise LaunchConfigError("启动配置文件不存在。请检查 --env-file，首次部署可从 backend/.env.example 创建实例配置。") from None
    except UnicodeError:
        raise LaunchConfigError("启动配置文件不是有效的 UTF-8，请转换编码后重试。") from None
    except OSError:
        raise LaunchConfigError("无法打开启动配置文件，请检查路径及读取权限。") from None
    return result


def _flag(values: dict[str, str], key: str) -> bool:
    value = values.get(key, "").strip().lower()
    if value in ("1", "true", "yes"):
        values[key] = "1"
        return True
    if value not in ("", "0", "false", "no"):
        raise LaunchConfigError(f"{key} 须设置为 true / false 或 1 / 0。")
    values[key] = "0"
    return False


def _backend_path(value: str, backend_dir: Path, key: str) -> Path:
    try:
        return (backend_dir / value).resolve()
    except (OSError, RuntimeError, ValueError):
        raise LaunchConfigError(f"{key} 的文件路径无效。") from None


def _database(values: dict[str, str], backend_dir: Path) -> tuple[Literal["sqlite", "postgresql"], Path | None]:
    key = "ZBZS_DATABASE_URL"
    raw = values.get(key, "").strip()
    if not raw:
        raise LaunchConfigError(f"须显式设置 {key}。")
    try:
        parsed = make_url(raw)
    except (ArgumentError, ValueError):
        raise LaunchConfigError(f"{key} 的连接串格式无效。") from None
    if parsed.drivername in ("postgresql", "postgresql+psycopg") and parsed.database:
        values[key] = raw
        return "postgresql", None
    if parsed.drivername not in ("sqlite", "sqlite+pysqlite"):
        raise LaunchConfigError(f"{key} 须使用 PostgreSQL 连接串或 SQLite 文件连接串。")
    if (not parsed.database or parsed.database == ":memory:" or parsed.database.startswith("file:")
            or parsed.query.get("uri") or any(part is not None for part in (parsed.host, parsed.port, parsed.username, parsed.password))):
        raise LaunchConfigError(f"{key} 须指定持久化的 SQLite 文件路径。")
    path = _backend_path(parsed.database, backend_dir, key)
    values[key] = parsed.set(database=path.as_posix()).render_as_string(hide_password=False)
    return "sqlite", path


def _security(values: dict[str, str]) -> None:
    signing_key = values.get("ZBZS_SIGNING_KEY", "")
    try:
        signing_key_size = len(signing_key.encode("utf-8"))
    except UnicodeError:
        signing_key_size = 0
    if not signing_key.strip() or signing_key_size < 32 or "\x00" in signing_key:
        raise LaunchConfigError("ZBZS_SIGNING_KEY 须至少包含 32 个有效的 UTF-8 字节。")
    username = values.get("ZBZS_BOOTSTRAP_ADMIN_USERNAME", "")
    password = values.get("ZBZS_BOOTSTRAP_ADMIN_PASSWORD", "")
    if bool(username) != bool(password):
        raise LaunchConfigError("ZBZS_BOOTSTRAP_ADMIN_USERNAME 和 ZBZS_BOOTSTRAP_ADMIN_PASSWORD 须同时设置或同时留空。")
    if username:
        try:
            values["ZBZS_BOOTSTRAP_ADMIN_USERNAME"] = checked_username(username)
        except ApiError:
            raise LaunchConfigError("ZBZS_BOOTSTRAP_ADMIN_USERNAME 的账号格式无效。") from None
        if len(password) < 12 or "\x00" in password:
            raise LaunchConfigError("ZBZS_BOOTSTRAP_ADMIN_PASSWORD 须至少包含 12 个字符。")


def _source(values: dict[str, str], mode: str) -> None:
    http_key = "ZBZS_DOUYINLIVE_HTTP_URL"
    ws_key = "ZBZS_DOUYINLIVE_WS_URL"
    api_key = "ZBZS_DOUYINLIVE_API_KEY"
    unit_key = "ZBZS_DOUYINLIVE_TIMESTAMP_UNIT"
    field_key = "ZBZS_DOUYINLIVE_TIMESTAMP_FIELD"
    keys = (http_key, ws_key, api_key)
    for key in (*keys, unit_key):
        values[key] = values.get(key, "").strip()
    values[field_key] = values.get(field_key, "").strip() or "common.createTime"
    if values[unit_key] not in ("", "seconds", "milliseconds"):
        raise LaunchConfigError(f"{unit_key} 须设置为 seconds、milliseconds 或留空。")
    if values[field_key] not in ("common.createTime", "eventTime"):
        raise LaunchConfigError(f"{field_key} 须设置为 common.createTime 或 eventTime。")
    if mode == "demo" and not any(values[key] for key in keys):
        return

    missing = [key for key in keys if not values[key]]
    if missing:
        raise LaunchConfigError(f"抖音直播源缺少配置 {'、'.join(missing)}。")
    for key, schemes in ((http_key, ("http", "https")), (ws_key, ("ws", "wss"))):
        try:
            if re.search(r"[\s\\?#\x00-\x1f\x7f]", values[key]):
                raise ValueError
            values[key] = _fixed_base(values[key], schemes)
        except ValueError:
            raise LaunchConfigError(f"{key} 的服务地址格式无效。") from None
    if not re.fullmatch(r"[!-~]+", values[api_key]):
        raise LaunchConfigError(f"{api_key} 须为有效的 Bearer 密钥。")


def validate_environment(env: Mapping[str, str], *, backend_dir: Path) -> LaunchConfig:
    values = dict(env)
    try:
        values[REPLY_SYNTHESIS_CONCURRENCY_ENV] = str(
            parse_reply_synthesis_concurrency(values.get(REPLY_SYNTHESIS_CONCURRENCY_ENV))
        )
    except ValueError as error:
        raise LaunchConfigError(str(error)) from None
    dev_mode = _flag(values, "ZBZS_DEV_MODE")
    demo_grants = _flag(values, "ZBZS_DEMO_GRANTS")
    fixture = _flag(values, "ZBZS_FIXTURE_SOURCE")
    if (fixture or demo_grants) and not dev_mode:
        raise LaunchConfigError("ZBZS_FIXTURE_SOURCE 和 ZBZS_DEMO_GRANTS 需要启用 ZBZS_DEV_MODE。")
    mode = "demo" if fixture else "source"
    if demo_grants and mode == "source":
        raise LaunchConfigError("真实源模式要求关闭 ZBZS_DEMO_GRANTS。")

    _security(values)
    database_kind, sqlite_path = _database(values, backend_dir)
    if database_kind == "sqlite" and not dev_mode:
        raise LaunchConfigError("非开发模式的 ZBZS_DATABASE_URL 须使用 PostgreSQL。")
    media_key = "ZBZS_MEDIA_DIR"
    media_dir = _backend_path(values.get(media_key, "").strip() or "data/media", backend_dir, media_key)
    values[media_key] = str(media_dir)
    _source(values, mode)
    endpoint = values.get(MINIMAX_ENDPOINT_ENV, "")
    if endpoint.strip() and minimax_endpoint(endpoint) is None:
        raise LaunchConfigError(f"{MINIMAX_ENDPOINT_ENV} 须为有效且不含凭据的 HTTPS 地址。")
    return LaunchConfig(mode=mode, database_kind=database_kind, media_dir=media_dir, dev_mode=dev_mode,
                        environment=values, sqlite_path=sqlite_path)
