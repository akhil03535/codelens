import logging
import re
import threading
import traceback
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import HTTPException, status

from app.config.settings import settings

logger = logging.getLogger(__name__)

_FIREBASE_APP_INITIALIZATION_LOCK = threading.RLock()
_SERVICE_ACCOUNT_EMAIL = re.compile(
    r"^[^@\s]+@(?P<project_id>[a-z0-9][a-z0-9-]*)\.iam\.gserviceaccount\.com$",
    re.IGNORECASE,
)
_PRIVATE_KEY_PEM_MARKERS = (
    ("-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"),
    ("-----BEGIN RSA PRIVATE KEY-----", "-----END RSA PRIVATE KEY-----"),
)


def _normalize_private_key(value: str) -> str:
    normalized = re.sub(r"\\+r\\+n", "\n", value)
    normalized = re.sub(r"\\+n", "\n", normalized)
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = [line.strip() for line in normalized.splitlines() if line.strip()]

    if not any(
        len(lines) > 2
        and lines[0] == header
        and lines[-1] == footer
        and lines.count(header) == 1
        and lines.count(footer) == 1
        for header, footer in _PRIVATE_KEY_PEM_MARKERS
    ):
        raise ValueError("Firebase Admin private key is not a complete PEM private key")

    return normalized


def _redact_firebase_secrets(text: str) -> str:
    private_key = settings.FIREBASE_PRIVATE_KEY
    sensitive_values = [
        settings.FIREBASE_PROJECT_ID.strip(),
        settings.FIREBASE_CLIENT_EMAIL.strip(),
        private_key,
        private_key.strip(),
        private_key.replace("\n", r"\n"),
        private_key.replace("\n", r"\\n"),
        private_key.replace("\\n", "\n"),
    ]
    try:
        normalized_private_key = _normalize_private_key(private_key)
        sensitive_values.extend(
            (
                normalized_private_key,
                normalized_private_key.replace("\n", r"\n"),
                normalized_private_key.replace("\n", r"\\n"),
            )
        )
    except ValueError:
        pass

    for value in sorted((value for value in sensitive_values if value), key=len, reverse=True):
        text = text.replace(value, "[REDACTED]")

    text = re.sub(
        r"\b[^@\s]+@[a-z0-9][a-z0-9-]*\.iam\.gserviceaccount\.com\b",
        "[REDACTED_SERVICE_ACCOUNT_EMAIL]",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"-----BEGIN (?:RSA )?PRIVATE KEY-----.*?-----END (?:RSA )?PRIVATE KEY-----",
        "[REDACTED_PRIVATE_KEY]",
        text,
        flags=re.DOTALL,
    )
    text = re.sub(
        r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b",
        "[REDACTED_TOKEN]",
        text,
    )
    return text


def _log_initialization_failure(stage: str, error: BaseException) -> None:
    formatted_traceback = "".join(
        traceback.format_exception(type(error), error, error.__traceback__)
    )
    logger.error(
        "Firebase Admin initialization failed "
        "(stage=%s, error_type=%s, error_message=%s)\n%s",
        stage,
        type(error).__name__,
        _redact_firebase_secrets(str(error)),
        _redact_firebase_secrets(formatted_traceback),
    )


class FirebaseAuthService:
    def __init__(self) -> None:
        self._app = None

    def _ensure_initialized(self):
        if not settings.FIREBASE_AUTH_ENABLED:
            logger.error("Firebase Authentication is disabled (configuration=FIREBASE_AUTH_ENABLED)")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Google sign-in is currently unavailable",
            )
        missing_variables = [
            name
            for name, value in (
                ("FIREBASE_PROJECT_ID", settings.FIREBASE_PROJECT_ID),
                ("FIREBASE_PRIVATE_KEY", settings.FIREBASE_PRIVATE_KEY),
                ("FIREBASE_CLIENT_EMAIL", settings.FIREBASE_CLIENT_EMAIL),
            )
            if not value.strip()
        ]
        if missing_variables:
            logger.error(
                "Firebase Admin configuration is incomplete (missing_variables=%s)",
                ",".join(missing_variables),
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Google sign-in is not configured",
            )

        project_id = settings.FIREBASE_PROJECT_ID.strip()
        client_email = settings.FIREBASE_CLIENT_EMAIL.strip()
        service_account_match = _SERVICE_ACCOUNT_EMAIL.fullmatch(client_email)
        if not service_account_match:
            logger.error("Firebase Admin client email has an invalid service-account format")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Google sign-in is not configured correctly",
            )
        if service_account_match.group("project_id").lower() != project_id.lower():
            logger.error(
                "Firebase Admin service-account project mismatch "
                "(configured_project_matches=false)"
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Google sign-in is not configured correctly",
            )

        try:
            private_key = _normalize_private_key(settings.FIREBASE_PRIVATE_KEY)
        except ValueError as exc:
            _log_initialization_failure("pem_validation", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Google sign-in is not configured correctly",
            )

        try:
            import firebase_admin
            from firebase_admin import credentials

            with _FIREBASE_APP_INITIALIZATION_LOCK:
                if self._app is None:
                    try:
                        self._app = firebase_admin.get_app()
                    except ValueError:
                        credential_info = {
                            "type": "service_account",
                            "project_id": project_id,
                            "private_key": private_key,
                            "client_email": client_email,
                            "token_uri": "https://oauth2.googleapis.com/token",
                        }
                        try:
                            credential = credentials.Certificate(credential_info)
                        except (KeyError, TypeError, ValueError) as exc:
                            _log_initialization_failure("certificate", exc)
                            raise HTTPException(
                                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                                detail="Google sign-in is not configured correctly",
                            ) from exc

                        try:
                            self._app = firebase_admin.initialize_app(
                                credential,
                                options={"projectId": project_id},
                            )
                        except ValueError:
                            # Another initializer may have registered the default app first.
                            self._app = firebase_admin.get_app()

                if self._app.project_id != project_id:
                    logger.error("Firebase Admin project mismatch (configured_project_matches=false)")
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail="Google sign-in is not configured correctly",
                    )
        except HTTPException:
            raise
        except Exception as exc:
            _log_initialization_failure("app_setup", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Google sign-in is not configured correctly",
            )

    def verify_token(self, token: str) -> dict[str, Any]:
        self._ensure_initialized()
        from firebase_admin import auth as firebase_auth
        from firebase_admin import exceptions as firebase_exceptions

        try:
            claims = firebase_auth.verify_id_token(
                token,
                app=self._app,
                check_revoked=True,
            )
        except (firebase_auth.ExpiredIdTokenError, firebase_auth.InvalidIdTokenError,
                firebase_auth.RevokedIdTokenError, firebase_auth.UserDisabledError):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired Google credentials",
            )
        except firebase_exceptions.FirebaseError as exc:
            logger.error(
                "Firebase token verification failed (error_type=%s)",
                type(exc).__name__,
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Google sign-in is temporarily unavailable",
            )
        except (ValueError, TypeError):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired Google credentials",
            )

        if (
            claims.get("aud") != settings.FIREBASE_PROJECT_ID
            or claims.get("iss") != f"https://securetoken.google.com/{settings.FIREBASE_PROJECT_ID}"
            or not claims.get("uid")
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired Google credentials",
            )
        return claims

    def create_user(
        self, email: str, password: str, display_name: Optional[str] = None
    ) -> dict[str, Any]:
        self._ensure_initialized()
        from firebase_admin import auth as firebase_auth
        from firebase_admin import exceptions as firebase_exceptions

        try:
            user = firebase_auth.create_user(
                email=email,
                password=password,
                display_name=display_name,
                app=self._app,
            )
            return {
                "uid": user.uid,
                "email": user.email,
                "display_name": user.display_name,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        except firebase_auth.EmailAlreadyExistsError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered",
            )
        except firebase_exceptions.FirebaseError as exc:
            logger.error("Firebase user creation failed (error_type=%s)", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Failed to create user",
            )

    def get_user(self, uid: str) -> dict[str, Any]:
        self._ensure_initialized()
        from firebase_admin import auth as firebase_auth
        from firebase_admin import exceptions as firebase_exceptions

        try:
            user = firebase_auth.get_user(uid, app=self._app)
            return {
                "uid": user.uid,
                "email": user.email,
                "display_name": user.display_name,
                "photo_url": user.photo_url,
                "provider": user.provider_id,
                "disabled": user.disabled,
            }
        except firebase_auth.UserNotFoundError:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        except firebase_exceptions.FirebaseError as exc:
            logger.error("Firebase user lookup failed (error_type=%s)", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to retrieve user",
            )

    def update_user(self, uid: str, **kwargs) -> dict[str, Any]:
        self._ensure_initialized()
        from firebase_admin import auth as firebase_auth
        from firebase_admin import exceptions as firebase_exceptions

        try:
            firebase_auth.update_user(uid, app=self._app, **kwargs)
            user = firebase_auth.get_user(uid, app=self._app)
            return {
                "uid": user.uid,
                "email": user.email,
                "display_name": user.display_name,
                "photo_url": user.photo_url,
            }
        except firebase_auth.UserNotFoundError:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        except firebase_exceptions.FirebaseError as exc:
            logger.error("Firebase user update failed (error_type=%s)", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Failed to update user",
            )

    def delete_user(self, uid: str) -> None:
        self._ensure_initialized()
        from firebase_admin import auth as firebase_auth
        from firebase_admin import exceptions as firebase_exceptions

        try:
            firebase_auth.delete_user(uid, app=self._app)
        except firebase_auth.UserNotFoundError:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        except firebase_exceptions.FirebaseError as exc:
            logger.error("Firebase user deletion failed (error_type=%s)", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to delete user",
            )

    def set_custom_claims(self, uid: str, claims: dict[str, Any]) -> None:
        self._ensure_initialized()
        from firebase_admin import auth as firebase_auth
        from firebase_admin import exceptions as firebase_exceptions

        try:
            firebase_auth.set_custom_user_claims(uid, claims, app=self._app)
        except firebase_exceptions.FirebaseError as exc:
            logger.error(
                "Firebase custom claims update failed (error_type=%s)",
                type(exc).__name__,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to set user claims",
            )

    def create_custom_token(
        self, uid: str, additional_claims: Optional[dict[str, Any]] = None
    ) -> str:
        self._ensure_initialized()
        from firebase_admin import auth as firebase_auth
        from firebase_admin import exceptions as firebase_exceptions

        try:
            token = firebase_auth.create_custom_token(
                uid,
                additional_claims,
                app=self._app,
            )
            return token.decode() if isinstance(token, bytes) else token
        except firebase_exceptions.FirebaseError as exc:
            logger.error(
                "Firebase custom token creation failed (error_type=%s)",
                type(exc).__name__,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to create token",
            )


firebase_service = FirebaseAuthService()
