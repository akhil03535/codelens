import asyncio
import socket
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine

from app import main
from app.config.settings import settings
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


def test_database_failure_category_detects_wrapped_dns_errors():
    error = OperationalError(
        "connect",
        {},
        socket.gaierror(-2, "Name or service not known"),
    )

    assert database_failure_category(error) == "dns_resolution"


def test_database_diagnostics_log_only_host_and_failure_category(monkeypatch, caplog):
    monkeypatch.setattr(
        settings,
        "DATABASE_URL",
        "postgresql+asyncpg://db-user:secret-password@db.example.com/"
        "app?sslmode=require&token=secret-query",
    )
    error = OperationalError(
        "connect",
        {},
        socket.gaierror(-2, "Name or service not known"),
    )

    log_database_failure(error, "startup")

    assert "host=db.example.com" in caplog.text
    assert "category=dns_resolution" in caplog.text
    assert "secret-password" not in caplog.text
    assert "secret-query" not in caplog.text
    assert "sslmode" not in caplog.text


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
