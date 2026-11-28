import logging
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import Request

from app.api.auth_routes import router as auth_router
from app.api.repository_routes import router as repo_router
from app.api.chat_routes import router as chat_router
from app.api.analysis_routes import router as analysis_router
from app.config.settings import settings
from app.database.session import create_tables

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting CodeLens AI API")
    try:
        await create_tables()
        logger.info("Database tables initialized")
    except Exception as exc:
        logger.error(
            "Database initialization failed (%s); continuing without database.",
            type(exc).__name__,
        )
    
    logger.info("Startup complete - embedding model will load on first request")
    yield
    try:
        from app.graph.neo4j_service import close_driver
        close_driver()
    except Exception:
        pass
    logger.info("Shutdown complete")


api_app = FastAPI(
    title="CodeLens AI",
    description="AI-powered codebase understanding platform",
    version="1.0.0",
    lifespan=lifespan,
)


@api_app.exception_handler(SQLAlchemyError)
async def database_error_handler(request: Request, exc: SQLAlchemyError):
    logger.error(
        "Database request failed: %s %s (%s)",
        request.method,
        request.url.path,
        type(exc).__name__,
    )
    return JSONResponse(
        status_code=503,
        content={"detail": "Database service is temporarily unavailable"},
    )


PREFIX = settings.API_PREFIX
api_app.include_router(auth_router, prefix=PREFIX)
api_app.include_router(repo_router, prefix=PREFIX)
api_app.include_router(chat_router, prefix=PREFIX)
api_app.include_router(analysis_router, prefix=PREFIX)


@api_app.get("/health")
async def health():
    return {"status": "healthy", "version": "1.0.0"}


app = CORSMiddleware(
    app=api_app,
    allow_origins=settings.CORS_ORIGINS or [],
    allow_credentials=settings.CORS_ALLOW_CREDENTIALS,
    allow_methods=settings.CORS_ALLOW_METHODS,
    allow_headers=settings.CORS_ALLOW_HEADERS,
)
