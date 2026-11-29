"""Expire private WAVs and raw comment text while retaining operational records."""

import argparse
import json
import os
import re
import stat
import sys
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .config import Settings
from .db import as_utc, create_engine_for, utc_now
from .narration_runtime import NARRATION_ORIGIN
from .runtime_models import CommentEvent, PlaybackTask


UUID4 = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
MEDIA_NAME = re.compile(rf"(?P<task>{UUID4})(?:\.wav|\.{UUID4}\.tmp)")
TERMINAL_TASKS = ("completed", "expired", "stopped", "failed")
ACTIVE_MODEL_JOBS = ("model_pending", "model_running")


class ScopeError(ValueError):
    """An error that can be displayed without exposing connection or file details."""


@dataclass
class Counts:
    media_wav: int = 0
    media_tmp: int = 0
    comment_texts: int = 0
    errors: int = 0


def positive_int(value: str) -> int:
    try:
        integer = int(value)
    except ValueError:
        integer = 0
    if integer < 1:
        raise argparse.ArgumentTypeError("须提供正整数")
    return integer


def parser_for_retention() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.retention",
        description="预演过期直播音频与评论正文清理。正式执行需显式添加 --apply。",
    )
    parser.add_argument("--media-hours", type=positive_int, help="最短音频保留小时数，需指定 ZBZS_MEDIA_DIR")
    parser.add_argument("--comment-days", type=positive_int, help="最短评论正文保留天数")
    parser.add_argument("--orphan-tmp", action="store_true", help="也清理符合命名且老于保留期的无任务临时文件")
    parser.add_argument("--apply", action="store_true", help="执行清理")
    return parser


def valid_directory(info: os.stat_result) -> bool:
    reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return stat.S_ISDIR(info.st_mode) and not reparse


@contextmanager
def windows_pins(root: Path):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_directory = kernel.CreateFileW
    open_directory.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    open_directory.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    invalid = ctypes.c_void_p(-1).value
    with ExitStack() as stack:
        for directory in (*reversed(root.parents), root):
            # Hold ancestors without FILE_SHARE_DELETE, and open the final component without reparse traversal.
            # FILE_READ_ATTRIBUTES, FILE_SHARE_READ|FILE_SHARE_WRITE, OPEN_EXISTING,
            # FILE_FLAG_BACKUP_SEMANTICS|FILE_FLAG_OPEN_REPARSE_POINT.
            handle = open_directory(str(directory), 0x80, 3, None, 3, 0x02200000, None)
            if handle in (None, invalid):
                raise OSError("Unable to pin media directory")
            stack.callback(close, handle)
            if not valid_directory(directory.lstat()):
                raise ScopeError("音频目录及父级必须是真实目录，不能使用符号链接或重解析点。")
        yield


@contextmanager
def open_media_root(root: Path):
    if os.name == "nt":
        with windows_pins(root):
            yield None
        return
    if (os.open not in os.supports_dir_fd or os.stat not in os.supports_dir_fd
            or os.unlink not in os.supports_dir_fd or os.scandir not in os.supports_fd
            or not hasattr(os, "O_NOFOLLOW")):
        raise ScopeError("当前系统不支持安全限定音频清理目录。")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root.anchor, flags)
    try:
        for part in root.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def media_root(value: str) -> Path:
    if not value.strip():
        raise ScopeError("清理音频时须显式设置 ZBZS_MEDIA_DIR。")
    configured = Path(value)
    root = configured.absolute()
    if ".." in configured.parts or root == Path(root.anchor) or (configured.drive and not configured.is_absolute()):
        raise ScopeError("ZBZS_MEDIA_DIR 须指向专用媒体子目录。")
    return root


def old_regular_file(info: os.stat_result, cutoff: float) -> bool:
    reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not reparse and info.st_mtime < cutoff


def stamp(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def clean_media(db: Session, root: Path, fd: int | None, cutoff: datetime, now: datetime,
                counts: Counts, *, apply: bool, orphan_tmp: bool) -> None:
    cutoff_time = cutoff.timestamp()
    file_ownership = select(PlaybackTask.status, PlaybackTask.expires_at, PlaybackTask.generation_expires_at)
    # Check the database/schema before considering even an orphaned temporary file.
    db.execute(file_ownership.limit(0))
    with os.scandir(root if fd is None else fd) as entries:
        for entry in entries:
            match = MEDIA_NAME.fullmatch(entry.name)
            if not match:
                continue
            temporary = entry.name.endswith(".tmp")
            target = root / entry.name if fd is None else entry.name
            try:
                previous = os.stat(target, dir_fd=fd, follow_symlinks=False)
                if not old_regular_file(previous, cutoff_time):
                    continue
                task = db.execute(file_ownership.where(PlaybackTask.id == match["task"])).one_or_none()
                if task is None:
                    if not temporary or not orphan_tmp:
                        continue
                elif (task.status not in TERMINAL_TASKS or as_utc(task.expires_at) >= cutoff
                      or (task.generation_expires_at and as_utc(task.generation_expires_at) > now)):
                    continue
                if apply:
                    current = os.stat(target, dir_fd=fd, follow_symlinks=False)
                    if stamp(current) != stamp(previous):
                        continue
                    os.unlink(target, dir_fd=fd)
            except FileNotFoundError:
                continue
            except OSError:
                counts.errors += 1
                continue
            if temporary:
                counts.media_tmp += 1
            else:
                counts.media_wav += 1


def clean_comments(db: Session, cutoff: datetime, *, apply: bool) -> int:
    open_task = select(PlaybackTask.id).where(
        PlaybackTask.comment_id == CommentEvent.id,
        PlaybackTask.status.not_in(TERMINAL_TASKS),
    ).exists()
    eligible = (
        CommentEvent.received_at < cutoff,
        CommentEvent.text != "",
        CommentEvent.source != NARRATION_ORIGIN,
        CommentEvent.decision.not_in(ACTIVE_MODEL_JOBS),
        ~open_task,
    )
    if not apply:
        return db.scalar(select(func.count()).select_from(CommentEvent).where(*eligible)) or 0
    changed = db.execute(update(CommentEvent).where(*eligible).values(text="")).rowcount
    db.commit()
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = parser_for_retention()
    args = parser.parse_args(argv)
    if args.media_hours is None and args.comment_days is None:
        parser.error("至少提供 --media-hours 或 --comment-days")
    if args.orphan_tmp and args.media_hours is None:
        parser.error("--orphan-tmp 要求同时提供 --media-hours")
    now = utc_now()
    try:
        media_cutoff = now - timedelta(hours=args.media_hours) if args.media_hours is not None else None
        comment_cutoff = now - timedelta(days=args.comment_days) if args.comment_days is not None else None
    except OverflowError:
        parser.error("保留期限超出可计算的日期范围")

    counts = Counts()
    try:
        url = os.getenv("ZBZS_DATABASE_URL", "").strip()
        if not url:
            raise ScopeError("须显式设置目标数据库 ZBZS_DATABASE_URL。")
        root = media_root(os.getenv("ZBZS_MEDIA_DIR", "")) if media_cutoff is not None else None
        engine = create_engine_for(Settings(database_url=url))
        try:
            if engine.url.get_backend_name() == "sqlite" and (
                not engine.url.database or not Path(engine.url.database).is_file()
            ):
                raise ScopeError("SQLite 清理要求现有数据库文件。")
            with (open_media_root(root) if root is not None else nullcontext()) as fd, Session(engine) as db:
                if root is not None and media_cutoff is not None:
                    clean_media(db, root, fd, media_cutoff, now, counts, apply=args.apply, orphan_tmp=args.orphan_tmp)
                    if counts.errors:
                        print("部分音频文件无法清理，请核对文件占用和目录权限。", file=sys.stderr)
                if comment_cutoff is not None:
                    counts.comment_texts = clean_comments(db, comment_cutoff, apply=args.apply)
        finally:
            engine.dispose()
    except ScopeError as error:
        counts.errors += 1
        print(str(error), file=sys.stderr)
    except (SQLAlchemyError, OSError, ImportError, ValueError):
        counts.errors += 1
        print("清理操作失败，请核对数据库连接、迁移、目录和访问权限。", file=sys.stderr)
    print(json.dumps({"mode": "apply" if args.apply else "dry_run", **asdict(counts)}))
    return 2 if counts.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
