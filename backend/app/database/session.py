import logging
import socket
import ssl
import threading

from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config.settings import settings

logger = logging.getLogger(__name__)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_engine_lock = threading.RLock()


class DatabaseConfigurationError(ValueError):
    pass


def normalize_database_url(database_url: str) -> URL:
    try:
        url = make_url(database_url.strip())
    except (ArgumentError, TypeError, ValueError) as exc:
        raise DatabaseConfigurationError(
            "DATABASE_URL is not a valid PostgreSQL connection URL"
        ) from exc

    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+asyncpg")
    elif url.drivername != "postgresql+asyncpg":
        raise DatabaseConfigurationError(
            "DATABASE_URL must use PostgreSQL with the asyncpg driver"
        )

    if not url.host:
        raise DatabaseConfigurationError("DATABASE_URL must include a database hostname")

    return url


def database_hostname() -> str:
    try:
        return normalize_database_url(settings.DATABASE_URL).host or "<missing>"
    except DatabaseConfigurationError:
        return "<invalid DATABASE_URL>"


def database_failure_category(error: BaseException) -> str:
    pending = [error]
    seen = set()
    saw_sqlalchemy_error = False

    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))

        if isinstance(current, DatabaseConfigurationError):
            return "invalid_configuration"
        if isinstance(current, socket.gaierror):
            return "dns_resolution"
        if isinstance(current, ssl.SSLError):
            return "tls_handshake"
        if isinstance(current, TimeoutError):
            return "connection_timeout"
        if isinstance(current, ConnectionRefusedError):
            return "connection_refused"
        if isinstance(current, (ArgumentError, ValueError)):
            return "invalid_database_url"
        if type(current).__name__ in {
            "InvalidPasswordError",
            "InvalidAuthorizationSpecificationError",
        }:
            return "authentication_rejected"
        if isinstance(current, SQLAlchemyError):
            saw_sqlalchemy_error = True

        for attribute in ("orig", "__cause__", "__context__"):
            nested = getattr(current, attribute, None)
            if isinstance(nested, BaseException):
                pending.append(nested)

    return "database_connection" if saw_sqlalchemy_error else "database_error"


def log_database_failure(error: BaseException, operation: str) -> None:
    logger.error(
        "PostgreSQL %s failed (category=%s, host=%s). Check the Render "
        "DATABASE_URL hostname, port, and Supabase network configuration.",
        operation,
        database_failure_category(error),
        database_hostname(),
    )


def _get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                _engine = create_async_engine(
                    normalize_database_url(settings.DATABASE_URL),
                    echo=settings.DEBUG,
                    pool_pre_ping=True,
                    pool_size=10,
                    max_overflow=20,
                    connect_args={"timeout": settings.DATABASE_CONNECT_TIMEOUT},
                )
    return _engine


def _get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        with _engine_lock:
            if _session_factory is None:
                _session_factory = async_sessionmaker(
                    _get_engine(),
                    class_=AsyncSession,
                    expire_on_commit=False,
                    autocommit=False,
                    autoflush=False,
                )
    return _session_factory


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncSession:
    async with _get_session_factory()() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def create_tables():
    async with _get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    logger.info("Database tables created")


async def drop_tables():
    async with _get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


async def check_database_connection() -> None:
    async with _get_engine().connect() as connection:
        await connection.execute(text("SELECT 1"))
