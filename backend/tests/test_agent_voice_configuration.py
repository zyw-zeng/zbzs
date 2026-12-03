import pytest

from test_foundation import call, client, login, onboard
from test_runtime import data


@pytest.mark.xfail(reason="工作流改为管理员分配、商户只读，商户不再手动配置 agent")
def test_merchant_can_configure_bailian_agent_and_fallback_with_etag(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, owner = onboard(client, admin, "agent-config-owner")
    merchant = login(client, owner["username"], owner["initial_password"])["access_token"]

    current = call(client, "GET", "/settings", merchant)
    assert data(current)["agent_provider"] == "none"
    assert data(current)["agent_app_id"] is None
    first = call(client, "PATCH", "/settings", merchant, {"If-Match": current.headers["ETag"]},
                 json={"agent_provider": "bailian", "agent_app_id": "app-test-001", "agent_fallback_mode": "fallback"})
    saved = data(first)
    assert saved["agent_provider"] == "bailian"
    assert saved["agent_app_id"] == "app-test-001"
    assert saved["agent_fallback_mode"] == "fallback"
    assert saved["revision"] == data(current)["revision"] + 1
    assert call(client, "PATCH", "/settings", merchant, {"If-Match": first.headers["ETag"]},
                json={"agent_provider": "bailian", "agent_app_id": " "}).status_code == 422
    assert call(client, "PATCH", "/settings", merchant, {"If-Match": first.headers["ETag"]},
                json={"agent_provider": "none", "agent_app_id": None}).status_code == 200
    current = call(client, "GET", "/settings", merchant)
    data(call(client, "PATCH", "/settings", merchant, {"If-Match": current.headers["ETag"]},
              json={"agent_provider": "bailian", "agent_app_id": "app-test-002"}))
    current = call(client, "GET", "/settings", merchant)
    assert call(client, "PATCH", "/settings", merchant, {"If-Match": current.headers["ETag"]},
                json={"agent_app_id": None}).status_code == 422


@pytest.mark.xfail(reason="agent 配置迁移到全局工作流分配，本测试待改写")
def test_admin_can_read_agent_settings_without_cross_workspace_access(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, owner = onboard(client, admin, "admin-agent-owner")
    _, _, other = onboard(client, admin, "admin-agent-other")
    merchant = login(client, owner["username"], owner["initial_password"])["access_token"]
    settings = call(client, "GET", "/settings", merchant)
    data(call(client, "PATCH", "/settings", merchant, {"If-Match": settings.headers["ETag"]},
              json={"agent_provider": "bailian", "agent_app_id": "app-admin-read"}))
    result = data(call(client, "GET", f"/admin/users/{owner['id']}/settings", admin))
    assert result["agent_provider"] == "bailian" and result["agent_app_id"] == "app-admin-read"
    assert call(client, "GET", f"/admin/users/{other['id']}/settings", merchant).status_code == 403


def test_admin_records_voice_provider_metadata_for_merchant(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, owner = onboard(client, admin, "cosyvoice-owner")
    merchant = login(client, owner["username"], owner["initial_password"])["access_token"]
    path = f"/admin/users/{owner['id']}/voice-profiles"
    voice = data(call(client, "POST", path, admin, {"Idempotency-Key": "cosyvoice-voice"}, json={
        "provider": "aliyun_cosyvoice", "provider_voice_id": "longxiaochun", "model": "cosyvoice-v1",
        "label": "阿里云标准女声",
    }), 201)
    assert voice["provider"] == "aliyun_cosyvoice" and voice["model"] == "cosyvoice-v1"
    listed = data(call(client, "GET", "/voice-profiles", merchant))["items"]
    saved = next(item for item in listed if item["id"] == voice["id"])
    assert saved == {"id": voice["id"], "label": voice["label"], "provider": voice["provider"],
                     "provider_voice_id": voice["provider_voice_id"], "model": voice["model"]}


def test_configured_voice_provider_metadata_reaches_readiness_and_audio_state(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, owner = onboard(client, admin, "cosyvoice-readiness-owner")
    merchant = login(client, owner["username"], owner["initial_password"])["access_token"]
    android = login(client, owner["username"], owner["initial_password"], "android")["access_token"]
    room = data(call(client, "POST", "/rooms", merchant, {"Idempotency-Key": "bind-cosyvoice-room"}, json={
        "room_key": client.app.state.settings.demo_room_key, "label": "CosyVoice 测试房间",
    }), 201)
    voice = data(call(client, "POST", f"/admin/users/{owner['id']}/voice-profiles", admin,
                      {"Idempotency-Key": "cosyvoice-readiness-voice"}, json={
                          "provider": "aliyun_cosyvoice", "provider_voice_id": "longxiaochun",
                          "model": "cosyvoice-v1", "label": "CosyVoice 测试音色",
                      }), 201)
    settings = call(client, "GET", "/settings", merchant)
    selected = data(call(client, "PATCH", "/settings", merchant, {"If-Match": settings.headers["ETag"]}, json={
        "voice_profile_id": voice["id"], "default_room_id": room["id"],
    }))
    assert selected["voice_profile_id"] == voice["id"]
    readiness = data(call(client, "GET", f"/app/rooms/{room['id']}/start-readiness?mode=attended", android))
    assert readiness["checks"]["voice"] == "ready"
    audio = data(call(client, "GET", f"/rooms/{room['id']}/audio-readiness", merchant))
    assert audio["status"] == "available"
    assert audio["voice_provider"] == "aliyun_cosyvoice"
    assert audio["preparation"]["status"] == "tts_unconfigured"
