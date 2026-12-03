"""Global models (LLM providers) managed by platform admins."""

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .accounts import Input, REDACT_HEADERS
from .contracts import ApiError, success
from .db import get_db
from .model_router import SUPPORTED_PROVIDERS
from .models import Model, WorkspaceModel
from .room_grants import owner_workspace_id
from .security import Principal, require_admin

router = APIRouter(prefix="/admin/models", tags=["admin"])


class CreateModel(Input):
    name: str = Field(min_length=1, max_length=100)
    provider: str = Field(min_length=1, max_length=24)
    model: str = Field(min_length=1, max_length=100)


class ModelPatch(Input):
    enabled: bool


def model_data(model: Model) -> dict:
    return {"id": model.id, "name": model.name, "provider": model.provider,
            "model": model.model, "enabled": model.enabled, "revision": model.revision}


@router.get("")
def list_models(request: Request, db: Session = Depends(get_db),
                _admin: Principal = Depends(require_admin)):
    models = db.scalars(select(Model).order_by(Model.name)).all()
    return success(request, {"items": [model_data(m) for m in models]}, headers=REDACT_HEADERS)


@router.post("")
def create_model(payload: CreateModel, request: Request, db: Session = Depends(get_db),
                 _admin: Principal = Depends(require_admin)):
    provider = payload.provider.strip()
    model = payload.model.strip()
    if provider not in SUPPORTED_PROVIDERS:
        raise ApiError(422, "model_provider_unsupported", "不支持的模型供应商")
    if db.scalar(select(Model.id).where(Model.model == model)):
        raise ApiError(409, "model_taken", "该模型已存在")
    row = Model(name=payload.name.strip(), provider=provider, model=model)
    db.add(row)
    db.commit()
    return success(request, model_data(row), status=201, headers=REDACT_HEADERS)


@router.patch("/{model_id}")
def update_model(model_id: str, payload: ModelPatch, request: Request,
                 db: Session = Depends(get_db), _admin: Principal = Depends(require_admin)):
    model = db.get(Model, model_id)
    if model is None:
        raise ApiError(404, "model_not_found", "未找到该模型")
    model.enabled = payload.enabled
    model.revision += 1
    db.commit()
    return success(request, model_data(model), headers=REDACT_HEADERS)


assignment_router = APIRouter(prefix="/admin/users/{user_id}/model", tags=["admin"])


class ModelAssignment(Input):
    model_id: str | None = None


@assignment_router.get("")
def get_model_assignment(user_id: str, request: Request, db: Session = Depends(get_db),
                         _admin: Principal = Depends(require_admin)):
    workspace_id = owner_workspace_id(db, user_id)
    row = db.get(WorkspaceModel, workspace_id)
    model = db.get(Model, row.model_id) if row else None
    return success(request, model_data(model) if model else None, headers=REDACT_HEADERS)


@assignment_router.put("")
def set_model_assignment(user_id: str, payload: ModelAssignment, request: Request,
                         db: Session = Depends(get_db), _admin: Principal = Depends(require_admin)):
    workspace_id = owner_workspace_id(db, user_id)
    row = db.get(WorkspaceModel, workspace_id)
    if payload.model_id:
        model = db.get(Model, payload.model_id)
        if model is None or not model.enabled:
            raise ApiError(422, "model_unavailable", "模型不存在或已停用")
        if row is None:
            db.add(WorkspaceModel(workspace_id=workspace_id, model_id=model.id))
        else:
            row.model_id = model.id
    elif row is not None:
        db.delete(row)
    db.commit()
    return success(request, None)
