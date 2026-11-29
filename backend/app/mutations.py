import json
from collections.abc import Callable

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .contracts import ApiError, success
from .models import IdempotencyRecord
from .security import Principal, opaque_digest


def idempotent(request: Request, db: Session, principal: Principal, operation: str, body: dict,
               mutate: Callable[[], tuple[int, dict, dict | None]], *, secret: bool = False):
    key = request.headers.get("idempotency-key", "").strip()
    if not key:
        raise ApiError(428, "idempotency_key_required", "此操作需要 Idempotency-Key")
    if len(key) > 120 or not key.isascii():
        raise ApiError(422, "invalid_idempotency_key", "Idempotency-Key 格式无效")
    digest = opaque_digest(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
    record = IdempotencyRecord(actor_id=principal.user_id, audience=principal.aud,
                               operation=operation, key=key, digest=digest, status=0, result={})
    try:
        with db.begin_nested():
            db.add(record)
            db.flush()
    except IntegrityError:
        saved = db.scalar(select(IdempotencyRecord).where(
            IdempotencyRecord.actor_id == principal.user_id, IdempotencyRecord.audience == principal.aud,
            IdempotencyRecord.operation == operation, IdempotencyRecord.key == key,
        ))
        if saved is None or saved.digest != digest:
            raise ApiError(409, "idempotency_conflict", "该幂等键已用于其他请求")
        headers = {"Cache-Control": "no-store"} if secret else {}
        headers["Idempotency-Replayed"] = "true"
        response = dict(saved.result)
        etag = response.pop("_response_etag", None)
        if etag:
            headers["ETag"] = etag
        return success(request, response, saved.status, headers)
    status, data, headers = mutate()
    record.status = status
    record.result = {key: value for key, value in data.items() if key != "initial_password"}
    if headers and headers.get("ETag"):
        record.result["_response_etag"] = headers["ETag"]
    db.commit()
    return success(request, data, status, headers)


def invalidate_live(request: Request, db: Session, workspace_id: str, *, reason: str,
                    user_id=None, auth_session_id=None, valid_until=None, device_id=None) -> None:
    hook = getattr(request.app.state, "invalidate_live_access", None)
    if hook is not None:
        hook(db, workspace_id, user_id=user_id, auth_session_id=auth_session_id,
             reason=reason, valid_until=valid_until, device_id=device_id)


def require_etag(request: Request, tag: str, details: dict, code: str) -> None:
    incoming = request.headers.get("if-match")
    if not incoming:
        raise ApiError(428, "if_match_required", "请先读取当前版本，再附上 If-Match 保存")
    if incoming.strip() != tag:
        raise ApiError(412, code, "配置已发生变化，请重新加载", details)
