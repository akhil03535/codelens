from unittest.mock import AsyncMock

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app import main
from app.api import auth_routes
from app.config.settings import settings
from app.database.session import get_db

PRODUCTION_ORIGIN = "https://codelens-v1cn.vercel.app"


async def _fake_db():
    yield object()


def _client(monkeypatch):
    monkeypatch.setattr(main, "create_tables", AsyncMock())
    monkeypatch.setitem(main.api_app.dependency_overrides, get_db, _fake_db)
    monkeypatch.setattr(settings, "CORS_ORIGINS", [PRODUCTION_ORIGIN])
    return TestClient(main.app, raise_server_exceptions=False)


def test_health_and_auth_preflight_are_lightweight_and_credentialed(monkeypatch):
    monkeypatch.setattr(settings, "CORS_ALLOW_CREDENTIALS", True)
    with _client(monkeypatch) as client:
        health = client.get("/health", headers={"Origin": PRODUCTION_ORIGIN})
        preflight = client.options(
            "/api/v1/auth/google",
            headers={
                "Origin": PRODUCTION_ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )

    assert health.status_code == 200
    assert health.json() == {"status": "healthy", "version": "1.0.0"}
    assert health.headers["access-control-allow-origin"] == PRODUCTION_ORIGIN
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == PRODUCTION_ORIGIN
    assert preflight.headers["access-control-allow-credentials"] == "true"
    assert "POST" in preflight.headers["access-control-allow-methods"]
    allowed_headers = preflight.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed_headers
    assert "content-type" in allowed_headers


def test_auth_post_schemas_keep_cors_on_expected_responses(monkeypatch):
    monkeypatch.setattr(auth_routes, "_enforce_rate_limit", AsyncMock())

    async def reject_google_token(token):
        raise HTTPException(status_code=401, detail="Invalid or expired Google credentials")

    monkeypatch.setattr(auth_routes, "_verified_google_claims", reject_google_token)
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    with _client(monkeypatch) as client:
        google = client.post(
            "/api/v1/auth/google",
            json={"id_token": "invalid-test-token"},
            headers={"Origin": PRODUCTION_ORIGIN},
        )
        refresh = client.post(
            "/api/v1/auth/refresh",
            json={},
            headers={"Origin": PRODUCTION_ORIGIN},
        )
        logout = client.post(
            "/api/v1/auth/logout",
            json={},
            headers={"Origin": PRODUCTION_ORIGIN},
        )
        signup_get = client.get("/api/v1/auth/signup")

    assert google.status_code == 401
    assert refresh.status_code == 401
    assert logout.status_code == 200
    assert signup_get.status_code == 405
    for response in (google, refresh, logout):
        assert response.headers["access-control-allow-origin"] == PRODUCTION_ORIGIN
        assert response.headers["access-control-allow-credentials"] == "true"
    assert "secure" in logout.headers["set-cookie"].lower()
    assert "samesite=none" in logout.headers["set-cookie"].lower()


def test_refresh_cookie_uses_forwarded_https_when_environment_is_unset(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    with _client(monkeypatch) as client:
        response = client.post(
            "/api/v1/auth/logout",
            json={},
            headers={
                "Origin": PRODUCTION_ORIGIN,
                "X-Forwarded-Proto": "https",
            },
        )

    cookie = response.headers["set-cookie"].lower()
    assert response.status_code == 200
    assert "secure" in cookie
    assert "samesite=none" in cookie


def test_database_errors_return_safe_cors_enabled_service_unavailable(monkeypatch):
    async def fail_rate_limit(request, db, action):
        raise OperationalError("rate-limit query", {}, RuntimeError("database unavailable"))

    monkeypatch.setattr(auth_routes, "_enforce_rate_limit", fail_rate_limit)
    with _client(monkeypatch) as client:
        response = client.post(
            "/api/v1/auth/google",
            json={"id_token": "invalid-test-token"},
            headers={"Origin": PRODUCTION_ORIGIN},
        )

    assert response.status_code == 503
    assert response.json() == {"detail": "Database service is temporarily unavailable"}
    assert response.headers["access-control-allow-origin"] == PRODUCTION_ORIGIN


def test_refresh_database_errors_return_safe_cors_enabled_service_unavailable(monkeypatch):
    async def fail_rate_limit(request, db, action):
        raise OperationalError("rate-limit query", {}, RuntimeError("database unavailable"))

    monkeypatch.setattr(auth_routes, "_enforce_rate_limit", fail_rate_limit)
    with _client(monkeypatch) as client:
        response = client.post(
            "/api/v1/auth/refresh",
            json={},
            headers={"Origin": PRODUCTION_ORIGIN},
        )

    assert response.status_code == 503
    assert response.json() == {"detail": "Database service is temporarily unavailable"}
    assert response.headers["access-control-allow-origin"] == PRODUCTION_ORIGIN
