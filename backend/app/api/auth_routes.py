import hashlib
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import case, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.auth.firebase_service import firebase_service
from app.auth.jwt import (
    create_access_token,
    get_current_active_user,
    hash_password,
    verify_password,
)
from app.config.settings import settings
from app.database.session import get_db
from app.models.models import AuthRateLimit, AuthRefreshSession, User
from app.schemas.schemas import (
    GoogleAuthRequest,
    LoginRequest,
    SignupRequest,
    TokenResponse,
    UserResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["Authentication"])
REFRESH_COOKIE_NAME = "codelens_refresh"
REFRESH_COOKIE_PATH = "/api/v1/auth"


def _secure_cookie_request(request: Request) -> bool:
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
    return (
        settings.ENVIRONMENT == "production"
        or request.url.scheme.lower() == "https"
        or forwarded_proto == "https"
    )


def _validate_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    allowed_origins = settings.CORS_ORIGINS or []
    if not origin or origin not in allowed_origins:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Request origin is not allowed")


def _set_refresh_cookie(response: Response, token: str, request: Request) -> None:
    secure = _secure_cookie_request(request)
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=token,
        max_age=settings.REFRESH_TOKEN_EXPIRATION_DAYS * 24 * 60 * 60,
        httponly=True,
        secure=secure,
        samesite="none" if secure else "lax",
        path=REFRESH_COOKIE_PATH,
    )


def _clear_refresh_cookie(response: Response, request: Request) -> None:
    secure = _secure_cookie_request(request)
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        httponly=True,
        secure=secure,
        samesite="none" if secure else "lax",
        path=REFRESH_COOKIE_PATH,
    )


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def _enforce_rate_limit(request: Request, db: AsyncSession, action: str) -> None:
    client_ip = request.client.host if request.client else "unknown"
    bucket_hash = _token_digest(f"{action}:{client_ip}")
    now = datetime.now(timezone.utc)
    window_start = now - timedelta(minutes=1)
    await db.execute(
        delete(AuthRateLimit).where(AuthRateLimit.window_started_at < now - timedelta(days=1))
    )
    statement = pg_insert(AuthRateLimit).values(
        bucket_hash=bucket_hash,
        window_started_at=now,
        request_count=1,
    )
    statement = statement.on_conflict_do_update(
        index_elements=[AuthRateLimit.bucket_hash],
        set_={
            "window_started_at": case(
                (AuthRateLimit.window_started_at <= window_start, now),
                else_=AuthRateLimit.window_started_at,
            ),
            "request_count": case(
                (AuthRateLimit.window_started_at <= window_start, 1),
                else_=AuthRateLimit.request_count + 1,
            ),
        },
    ).returning(AuthRateLimit.request_count)
    result = await db.execute(statement)
    request_count = result.scalar_one()
    await db.commit()
    if request_count > 10:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many authentication attempts. Try again shortly.",
            headers={"Retry-After": "60"},
        )


def _new_refresh_token() -> str:
    return secrets.token_urlsafe(48)


async def _create_session(db: AsyncSession, user: User) -> tuple[AuthRefreshSession, str]:
    token = _new_refresh_token()
    now = datetime.now(timezone.utc)
    await db.execute(
        delete(AuthRefreshSession).where(
            AuthRefreshSession.user_id == user.id,
            AuthRefreshSession.expires_at < now - timedelta(days=1),
        )
    )
    session = AuthRefreshSession(
        user_id=user.id,
        token_hash=_token_digest(token),
        expires_at=now + timedelta(days=settings.REFRESH_TOKEN_EXPIRATION_DAYS),
    )
    db.add(session)
    await db.flush()
    return session, token


async def _login_response(
    db: AsyncSession,
    user: User,
    response: Response,
    request: Request,
) -> TokenResponse:
    session, refresh_token = await _create_session(db, user)
    await db.commit()
    await db.refresh(user)
    _set_refresh_cookie(response, refresh_token, request)
    return TokenResponse(
        access_token=create_access_token(user.id, user.email, session_id=session.id),
        user=UserResponse.model_validate(user),
    )


async def _verified_google_claims(id_token: str) -> dict:
    claims = await run_in_threadpool(firebase_service.verify_token, id_token)
    firebase_claims = claims.get("firebase") or {}
    if firebase_claims.get("sign_in_provider") != "google.com":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Use a Google sign-in credential")
    email = claims.get("email")
    if claims.get("email_verified") is not True or not isinstance(email, str) or not email or len(email) > 255:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "A verified Google email is required")
    return claims


def _google_username(email: str, uid: str) -> str:
    local_part = email.partition("@")[0].lower()
    base = re.sub(r"[^a-z0-9_-]", "-", local_part).strip("_-")[:38]
    if len(base) < 3:
        base = "google-user"
    suffix = re.sub(r"[^a-z0-9]", "", uid.lower())[-8:]
    return f"{base}-{suffix or secrets.token_hex(4)}"[:50]


@router.post("/signup", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def signup(
    req: SignupRequest,
    response: Response,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    _validate_origin(request)
    await _enforce_rate_limit(request, db, "signup")
    email = str(req.email).lower()
    result = await db.execute(select(User).where(func.lower(User.email) == email))
    if result.scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")

    result = await db.execute(select(User).where(User.username == req.username))
    if result.scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, "Username taken")

    user = User(
        email=email,
        username=req.username,
        hashed_password=hash_password(req.password),
        full_name=req.full_name,
        auth_provider="password",
    )
    db.add(user)
    try:
        await db.flush()
        return await _login_response(db, user, response, request)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Email or username already registered")


@router.post("/login", response_model=TokenResponse)
async def login(
    req: LoginRequest,
    response: Response,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    _validate_origin(request)
    await _enforce_rate_limit(request, db, "login")
    result = await db.execute(select(User).where(func.lower(User.email) == str(req.email).lower()))
    user = result.scalar_one_or_none()

    if not user or not verify_password(req.password, user.hashed_password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Account deactivated")

    return await _login_response(db, user, response, request)


@router.post("/google", response_model=TokenResponse)
async def google_login(
    req: GoogleAuthRequest,
    response: Response,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    _validate_origin(request)
    await _enforce_rate_limit(request, db, "google")
    claims = await _verified_google_claims(req.id_token)
    firebase_uid = claims["uid"]
    email = str(claims["email"]).lower()

    result = await db.execute(select(User).where(User.firebase_uid == firebase_uid))
    user = result.scalar_one_or_none()
    if user:
        if not user.is_active:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Account deactivated")
        return await _login_response(db, user, response, request)

    result = await db.execute(select(User).where(func.lower(User.email) == email))
    if result.scalar_one_or_none():
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "An account with this email already exists. Sign in first, then link Google from Settings.",
        )

    user = User(
        email=email,
        username=_google_username(email, firebase_uid),
        hashed_password=None,
        full_name=claims.get("name")[:255] if isinstance(claims.get("name"), str) else None,
        firebase_uid=firebase_uid,
        profile_picture=(
            claims.get("picture")
            if isinstance(claims.get("picture"), str) and len(claims["picture"]) <= 2048
            else None
        ),
        auth_provider="google",
        is_verified=True,
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        result = await db.execute(select(User).where(User.firebase_uid == firebase_uid))
        existing_user = result.scalar_one_or_none()
        if existing_user:
            if not existing_user.is_active:
                raise HTTPException(status.HTTP_403_FORBIDDEN, "Account deactivated")
            return await _login_response(db, existing_user, response, request)
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "An account with this email already exists. Sign in first, then link Google from Settings.",
        )

    return await _login_response(db, user, response, request)


@router.post("/google/link", response_model=UserResponse)
async def link_google_account(
    req: GoogleAuthRequest,
    request: Request,
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
):
    _validate_origin(request)
    await _enforce_rate_limit(request, db, "google-link")
    claims = await _verified_google_claims(req.id_token)
    email = str(claims["email"]).lower()
    if email != user.email.lower():
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "The verified Google email must match the signed-in account",
        )

    result = await db.execute(
        select(User).where(User.firebase_uid == claims["uid"], User.id != user.id)
    )
    if result.scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, "This Google account is already linked")
    if user.firebase_uid and user.firebase_uid != claims["uid"]:
        raise HTTPException(status.HTTP_409_CONFLICT, "A different Google account is already linked")

    user.firebase_uid = claims["uid"]
    picture = claims.get("picture")
    if isinstance(picture, str) and len(picture) <= 2048:
        user.profile_picture = picture
    user.auth_provider = "password+google" if user.hashed_password else "google"
    user.is_verified = True
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "This Google account is already linked")
    await db.refresh(user)
    return UserResponse.model_validate(user)


@router.post("/refresh", response_model=TokenResponse)
async def refresh_session(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    _validate_origin(request)
    await _enforce_rate_limit(request, db, "refresh")
    refresh_token = request.cookies.get(REFRESH_COOKIE_NAME)
    if not refresh_token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Refresh session is missing")

    now = datetime.now(timezone.utc)
    token_hash = _token_digest(refresh_token)
    result = await db.execute(
        select(AuthRefreshSession, User)
        .join(User, User.id == AuthRefreshSession.user_id)
        .where(
            AuthRefreshSession.token_hash == token_hash,
            AuthRefreshSession.revoked_at.is_(None),
            AuthRefreshSession.expires_at > now,
            User.is_active.is_(True),
        )
    )
    row = result.one_or_none()
    if not row:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Refresh session is invalid or expired")

    session, user = row
    new_refresh_token = _new_refresh_token()
    updated = await db.execute(
        update(AuthRefreshSession)
        .where(
            AuthRefreshSession.id == session.id,
            AuthRefreshSession.token_hash == token_hash,
            AuthRefreshSession.revoked_at.is_(None),
            AuthRefreshSession.expires_at > now,
        )
        .values(
            token_hash=_token_digest(new_refresh_token),
            expires_at=now + timedelta(days=settings.REFRESH_TOKEN_EXPIRATION_DAYS),
        )
    )
    if updated.rowcount != 1:
        await db.rollback()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Refresh session is invalid or expired")
    await db.commit()
    _set_refresh_cookie(response, new_refresh_token, request)
    return TokenResponse(
        access_token=create_access_token(user.id, user.email, session_id=session.id),
        user=UserResponse.model_validate(user),
    )


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    _validate_origin(request)
    refresh_token = request.cookies.get(REFRESH_COOKIE_NAME)
    if refresh_token:
        await db.execute(
            update(AuthRefreshSession)
            .where(
                AuthRefreshSession.token_hash == _token_digest(refresh_token),
                AuthRefreshSession.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(timezone.utc))
        )
        await db.commit()
    _clear_refresh_cookie(response, request)
    return {"status": "signed_out"}


@router.get("/me", response_model=UserResponse)
async def get_me(user: User = Depends(get_current_active_user)):
    return UserResponse.model_validate(user)
