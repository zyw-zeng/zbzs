from app.realtime import build_realtime_signature, changed_topics
from app.security import authenticate_token
from test_foundation import call, client, login, onboard


def test_realtime_endpoint_requires_web_dashboard_session(client):
    assert call(client, "GET", "/events").status_code == 401

    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, merchant_data = onboard(client, admin, "realtime_merchant")
    android = login(client, "realtime_merchant", merchant_data["initial_password"], "android")["access_token"]
    assert call(client, "GET", "/events", android).status_code == 401


def test_realtime_signature_is_scoped_and_exposes_only_aggregates(client):
    admin_token = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, first = onboard(client, admin_token, "realtime_first")
    _, _, second = onboard(client, admin_token, "realtime_second")

    with client.app.state.session_factory() as db:
        first_principal = authenticate_token(db, login(client, "realtime_first", first["initial_password"])["access_token"],
                                             client.app.state.settings)
        admin_principal = authenticate_token(db, admin_token, client.app.state.settings)
        first_signature = build_realtime_signature(db, first_principal.workspace_id)
        second_signature = build_realtime_signature(db, second["workspace_id"])
        all_signature = build_realtime_signature(db, admin_principal.workspace_id)

    assert first_signature["users"]["audit"]["count"] > 0
    assert second_signature["users"]["audit"]["count"] > 0
    assert all_signature["users"]["audit"]["count"] >= (
        first_signature["users"]["audit"]["count"] + second_signature["users"]["audit"]["count"]
    )
    assert "text" not in repr(first_signature)
    assert set(changed_topics(first_signature, second_signature)) <= {"operations", "analytics", "users"}


def test_realtime_signature_reports_audit_changes_for_admin_scope(client):
    admin_token = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    with client.app.state.session_factory() as db:
        before = build_realtime_signature(db)
    onboard(client, admin_token, "realtime_audit")
    with client.app.state.session_factory() as db:
        after = build_realtime_signature(db)
    assert "users" in changed_topics(before, after)
