import asyncio
import errno
import socket
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine

from app import main
from app.config.settings import Settings, settings
from app.database import session as database_session
from app.database.session import (
    DatabaseConfigurationError,
    database_failure_category,
    log_database_failure,
    normalize_database_url,
)


def test_supabase_session_pooler_url_is_asyncpg_compatible_and_keeps_ssl():
    url = normalize_database_url(
        "postgres://postgres.project-ref:p%40ss@"
        "aws-0-us-east-1.pooler.supabase.com:5432/postgres"
        "?sslmode=require&application_name=codelens"
    )

    assert url.drivername == "postgresql+asyncpg"
    assert url.host == "aws-0-us-east-1.pooler.supabase.com"
    assert url.port == 5432
    assert url.password == "p@ss"
    assert url.query == {
        "sslmode": "require",
        "application_name": "codelens",
    }
    engine = create_async_engine(url)
    try:
        assert engine.dialect.driver == "asyncpg"
        assert engine.url.query["sslmode"] == "require"
    finally:
        asyncio.run(engine.dispose())


def test_invalid_or_non_postgresql_urls_fail_without_echoing_url():
    secret_url = "mysql://user:do-not-log@db.invalid/database?token=private"

    try:
        normalize_database_url(secret_url)
    except DatabaseConfigurationError as exc:
        assert secret_url not in str(exc)
        assert "do-not-log" not in str(exc)
    else:
        raise AssertionError("non-PostgreSQL URL should be rejected")


def test_missing_database_url_does_not_block_production_liveness():
    configuration = Settings(
        _env_file=None,
        ENVIRONMENT="production",
        DATABASE_URL="",
        JWT_SECRET="test-jwt-secret",
        STRIPE_SECRET_KEY="test-stripe-secret",
    )

    assert configuration.DATABASE_URL == ""


def test_missing_database_url_keeps_health_alive_and_auth_not_ready(
    monkeypatch,
    caplog,
):
    monkeypatch.setattr(settings, "DATABASE_URL", "")
    monkeypatch.setattr(database_session, "_engine", None)
    monkeypatch.setattr(database_session, "_session_factory", None)

    with TestClient(main.app, raise_server_exceptions=False) as client:
        health = client.get("/health")
        readiness = client.get("/health/ready")
        auth = client.post(
            "/api/v1/auth/google",
            json={"id_token": "must-not-be-logged"},
            headers={"Origin": "https://codelens-v1cn.vercel.app"},
        )

    assert health.status_code == 200
    assert readiness.status_code == 503
    assert readiness.json() == {"status": "not_ready", "database": "unavailable"}
    assert auth.status_code == 503
    assert "must-not-be-logged" not in auth.text
    assert "must-not-be-logged" not in caplog.text


def test_database_failure_category_detects_wrapped_dns_errors():
    error = OperationalError(
        "connect",
        {},
        socket.gaierror(-2, "Name or service not known"),
    )

    assert database_failure_category(error) == "dns_resolution"


def test_database_failure_category_detects_unreachable_network():
    error = OperationalError(
        "connect",
        {},
        OSError(errno.ENETUNREACH, "Network is unreachable"),
    )

    assert database_failure_category(error) == "network_unreachable"


def test_database_diagnostics_log_only_host_and_failure_category(monkeypatch, caplog):
    monkeypatch.setattr(
        settings,
        "DATABASE_URL",
        "postgresql+asyncpg://db-user:secret-password@db.example.com/"
        "app?sslmode=require&token=secret-query",
    )
    monkeypatch.setattr(
        database_session,
        "resolve_database_address_families",
        AsyncMock(return_value="IPv4,IPv6"),
    )
    error = OperationalError(
        "connect",
        {},
        socket.gaierror(-2, "Name or service not known"),
    )

    asyncio.run(log_database_failure(error, "startup"))

    assert "host=db.example.com" in caplog.text
    assert "port=5432" in caplog.text
    assert "driver=postgresql+asyncpg" in caplog.text
    assert "sslmode=require" in caplog.text
    assert "resolved_families=IPv4,IPv6" in caplog.text
    assert "category=dns_resolution" in caplog.text
    assert "secret-password" not in caplog.text
    assert "secret-query" not in caplog.text


def test_health_is_liveness_and_readiness_reports_database_failure(monkeypatch):
    monkeypatch.setattr(main, "create_tables", AsyncMock())
    check_connection = AsyncMock(
        side_effect=OperationalError(
            "connect",
            {},
            socket.gaierror(-2, "Name or service not known"),
        )
    )
    monkeypatch.setattr(main, "check_database_connection", check_connection)

    with TestClient(main.app, raise_server_exceptions=False) as client:
        health = client.get("/health")
        readiness = client.get("/health/ready")

    assert health.status_code == 200
    assert health.json() == {"status": "healthy", "version": "1.0.0"}
    assert readiness.status_code == 503
    assert readiness.json() == {
        "status": "not_ready",
        "database": "unavailable",
    }
    check_connection.assert_awaited_once()
