"""管理端配置 TTS 供应商的 API Key / 端点 / 模型，并拉取音色列表 + 试听。"""

import base64

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy.orm import Session

from .accounts import Input, REDACT_HEADERS
from .contracts import ApiError, success
from .db import get_db
from .models import ProviderConfig
from .model_router import ModelSelectorRouter, SelectorError, save_model_override
from .security import Principal, require_admin
from .tts_router import SUPPORTED_PROVIDERS, TTSRouter, TtsError, synthesize_voice

router = APIRouter(prefix="/admin/provider-config", tags=["admin"])

PROVIDER_LABELS = {
    "minimax": "MiniMax",
    "aliyun_cosyvoice": "阿里云 CosyVoice",
    "qwen_tts": "Qwen-Audio-TTS",
}

MODEL_PROVIDER_LABELS = {
    "bailian": "阿里云百炼",
    "deepseek": "DeepSeek",
}

MODEL_PROVIDERS = ("bailian", "deepseek")

PREVIEW_TEXT = "你好，这是一段直播助手音色试听。"


class ProviderConfigInput(Input):
    api_key: str = Field(default="", max_length=400)
    endpoint: str = Field(default="", max_length=300)


class PreviewInput(Input):
    provider: str = Field(max_length=24)
    voice_id: str = Field(min_length=1, max_length=100)
    model: str = Field(default="", max_length=80)


class TestInput(Input):
    model: str = Field(default="", max_length=80)


def mask_key(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "****"
    return value[:4] + "****" + value[-4:]


@router.get("")
def list_configs(request: Request, db: Session = Depends(get_db),
                 _admin: Principal = Depends(require_admin)):
    tts = TTSRouter.from_env()
    items = []
    for provider in SUPPORTED_PROVIDERS:
        row = db.get(ProviderConfig, provider)
        cfg = tts.provider_config(provider)
        items.append({
            "provider": provider, "label": PROVIDER_LABELS.get(provider, provider), "kind": "tts",
            "configured": bool(cfg.get("configured", False)),
            "api_key_masked": mask_key(row.api_key) if row else "",
            "has_key": bool(row and row.api_key),
            "endpoint": (row.endpoint if row and row.endpoint else "") or cfg.get("endpoint", ""),
        })
    model_router = ModelSelectorRouter.from_env()
    for provider in MODEL_PROVIDERS:
        row = db.get(ProviderConfig, provider)
        cfg = model_router.provider_config(provider)
        items.append({
            "provider": provider, "label": MODEL_PROVIDER_LABELS.get(provider, provider), "kind": "model",
            "configured": bool(cfg.get("configured", False)),
            "api_key_masked": mask_key(row.api_key) if row else "",
            "has_key": bool(row and row.api_key),
            "endpoint": (row.endpoint if row and row.endpoint else "") or cfg.get("endpoint", ""),
        })
    return success(request, {"items": items}, headers=REDACT_HEADERS)


@router.put("/{provider}")
def put_config(provider: str, payload: ProviderConfigInput, request: Request,
               db: Session = Depends(get_db), _admin: Principal = Depends(require_admin)):
    if provider in MODEL_PROVIDERS:
        save_model_override(db, provider, payload.api_key.strip(), payload.endpoint.strip())
        db.commit()
        configured = ModelSelectorRouter.from_env().provider_configured(provider)
        return success(request, {"provider": provider, "configured": configured}, headers=REDACT_HEADERS)
    if provider not in SUPPORTED_PROVIDERS:
        raise ApiError(404, "provider_not_found", "不支持的供应商")
    from .tts_router import save_override
    save_override(db, provider, payload.api_key.strip(), payload.endpoint.strip())
    db.commit()
    configured = TTSRouter.from_env().provider_configured(provider)
    return success(request, {"provider": provider, "configured": configured}, headers=REDACT_HEADERS)


@router.post("/{provider}/test")
async def test_model_provider(provider: str, request: Request, payload: TestInput | None = None,
                              _admin: Principal = Depends(require_admin)):
    if provider not in MODEL_PROVIDERS:
        raise ApiError(404, "provider_not_found", "仅支持大模型供应商测试")
    router = ModelSelectorRouter.from_env()
    if not router.provider_configured(provider):
        raise ApiError(503, "provider_unconfigured", "请先配置该供应商的 API Key。")
    model = (payload.model.strip() if payload else "") or None
    try:
        reply = await router.test_provider(provider, model=model)
    except SelectorError as error:
        raise ApiError(502, "model_test_failed", "模型调用失败，请检查 API Key。", {"reason": error.code}) from None
    return success(request, {"provider": provider, "ok": True, "reply": reply}, headers=REDACT_HEADERS)


@router.post("/{provider}/voices")
async def fetch_voices(provider: str, request: Request, _admin: Principal = Depends(require_admin)):
    if provider not in SUPPORTED_PROVIDERS:
        raise ApiError(404, "provider_not_found", "不支持的 TTS 供应商")
    tts = TTSRouter.from_env()
    if not tts.provider_configured(provider):
        raise ApiError(503, "provider_unconfigured", "请先在「供应商配置」填写该供应商的 API Key。")
    try:
        voices = await tts.list_voices(provider)
    except TtsError as error:
        raise ApiError(502, "voice_list_failed", "获取音色列表失败，请检查 API Key。", {"reason": error.code}) from None
    return success(request, {"items": voices}, headers=REDACT_HEADERS)


@router.post("/preview")
async def preview_voice(request: Request, payload: PreviewInput,
                        _admin: Principal = Depends(require_admin)):
    tts = TTSRouter.from_env()
    if not tts.provider_configured(payload.provider):
        raise ApiError(503, "provider_unconfigured", "请先配置该供应商的 API Key。")
    try:
        audio = await synthesize_voice(tts, PREVIEW_TEXT, payload.provider, payload.voice_id,
                                       payload.model or None)
    except TtsError as error:
        raise ApiError(502, "preview_failed", "试听失败，请检查音色 ID 或 API Key。", {"reason": error.code, "detail": error.detail}) from None
    return success(request, {
        "format": "audio/wav", "duration_ms": audio.duration_ms,
        "wav_base64": base64.b64encode(audio.wav).decode("ascii"),
    }, headers={"Cache-Control": "private, no-store"})
